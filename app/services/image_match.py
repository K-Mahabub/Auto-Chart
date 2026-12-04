"""Product-photo matching: DINOv2 embeddings + SIFT/RANSAC re-ranking.

Refactored from `Image recognizar/matcher.py`: embeddings live in `product_images.embedding`
(one index per shop) instead of an .npz over a folder. Everything here is optional – if torch /
transformers / opencv are not installed, `available()` is False and callers fall back to vision AI.
"""
from __future__ import annotations

import io
import logging
import os
import threading
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Product, ProductImage

log = logging.getLogger(__name__)

MODEL_NAME = "facebook/dinov2-base"
DIM = 768
RERANK_TOP = 10
INLIER_SATURATION = 50
INLIER_WEIGHT = 0.5

try:  # heavy optional deps
    import cv2
    import numpy as np
    import torch
    from PIL import Image, ImageOps
    from transformers import AutoImageProcessor, AutoModel
    _DEPS = True
    _DEPS_ERROR = ""
except Exception as _e:  # pragma: no cover - depends on install
    _DEPS = False
    _DEPS_ERROR = f"{type(_e).__name__}: {_e}"

_model_lock = threading.Lock()
_processor = None
_model = None
_index_lock = threading.Lock()
_index: dict[int, "ShopIndex"] = {}  # shop_id -> cached vectors


def available() -> bool:
    return _DEPS and get_settings().image_match_enabled


def load_image(data: bytes | str):
    img = Image.open(io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data)
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def _load_model():
    global _processor, _model
    with _model_lock:
        if _model is None:
            torch.set_num_threads(max(1, os.cpu_count() or 1))
            _processor = AutoImageProcessor.from_pretrained(MODEL_NAME)
            _model = AutoModel.from_pretrained(MODEL_NAME).eval()
    return _processor, _model


def embed_images(images) -> "np.ndarray":
    processor, model = _load_model()
    flipped = [ImageOps.mirror(im) for im in images]
    with torch.no_grad():
        out = model(**processor(images=images + flipped, return_tensors="pt"))
    cls = out.last_hidden_state[:, 0]
    patch = out.last_hidden_state[:, 1:].mean(dim=1)
    feats = torch.nn.functional.normalize(cls, dim=-1) + torch.nn.functional.normalize(patch, dim=-1)
    n = len(images)
    feats = torch.nn.functional.normalize(feats[:n] + feats[n:], dim=-1)
    return feats.cpu().numpy().astype(np.float32)


def embed_bytes(data: bytes) -> bytes:
    return embed_images([load_image(data)])[0].tobytes()


# ---------- SIFT geometric verification ----------
_sift = None


def _sift_features(img):
    global _sift
    if _sift is None:
        _sift = cv2.SIFT.create(nfeatures=2000)
    gray = np.array(img.convert("L"))
    scale = 800 / max(gray.shape)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return _sift.detectAndCompute(gray, None)


def _inliers(q_feats, c_feats) -> int:
    kq, dq = q_feats
    kc, dc = c_feats
    if dq is None or dc is None or len(kq) < 4 or len(kc) < 4:
        return 0
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(dq, dc, k=2)
    good = [m for m, *rest in matches if rest and m.distance < 0.75 * rest[0].distance]
    if len(good) < 4:
        return 0
    src = np.array([kq[m.queryIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
    dst = np.array([kc[m.trainIdx].pt for m in good], dtype=np.float32).reshape(-1, 1, 2)
    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
    return int(mask.sum()) if mask is not None else 0


# ---------- per-shop index ----------
@dataclass
class ShopIndex:
    image_ids: list
    skus: list
    paths: list
    vectors: "np.ndarray"


def invalidate(shop_id: int) -> None:
    with _index_lock:
        _index.pop(shop_id, None)


def _embed_missing(db: Session, shop_id: int) -> None:
    """Embed product images uploaded while matching was unavailable (e.g. before torch was installed)."""
    missing = db.scalars(
        select(ProductImage).join(Product, Product.id == ProductImage.product_id)
        .where(Product.shop_id == shop_id, ProductImage.embedding.is_(None))
    ).all()
    if not missing:
        return
    media_dir = get_settings().media_dir
    for img in missing:
        try:
            img.embedding = embed_bytes((media_dir / img.path).read_bytes())
        except Exception:
            log.exception("embedding failed for product image %s", img.id)
    db.commit()
    log.info("embedded %d product images for shop %s", len(missing), shop_id)


def _get_index(db: Session, shop_id: int) -> ShopIndex:
    with _index_lock:
        if shop_id in _index:
            return _index[shop_id]
    _embed_missing(db, shop_id)
    rows = db.execute(
        select(ProductImage.id, Product.sku, ProductImage.path, ProductImage.embedding)
        .join(Product, Product.id == ProductImage.product_id)
        .where(Product.shop_id == shop_id, Product.is_active.is_(True), ProductImage.embedding.is_not(None))
    ).all()
    vecs = [np.frombuffer(r.embedding, dtype=np.float32) for r in rows if len(r.embedding) == DIM * 4]
    rows = [r for r in rows if len(r.embedding) == DIM * 4]
    idx = ShopIndex([r.id for r in rows], [r.sku for r in rows], [r.path for r in rows],
                    np.stack(vecs) if vecs else np.zeros((0, DIM), np.float32))
    with _index_lock:
        _index[shop_id] = idx
    return idx


def match_product(db: Session, shop_id: int, image_bytes: bytes) -> dict | None:
    """Return {"sku", "similarity", "inliers"} of the best confident match, or None."""
    if not available():
        log.warning("image matching is off: %s", "IMAGE_MATCH_ENABLED=false" if _DEPS else
                    f"vision packages failed to import ({_DEPS_ERROR})")
        return None
    s = get_settings()
    idx = _get_index(db, shop_id)
    if len(idx.image_ids) == 0:
        log.info("shop %s has no product images to match against", shop_id)
        return None
    q_img = load_image(image_bytes)
    q = embed_images([q_img])[0]
    sims = idx.vectors @ q
    top = np.argsort(-sims)[:RERANK_TOP]
    q_feats = _sift_features(q_img)
    best = None
    for i in top:
        sim = float(sims[i])
        try:
            inl = _inliers(q_feats, _sift_features(load_image(str(s.media_dir / idx.paths[i]))))
        except Exception:
            inl = 0
        bonus = INLIER_WEIGHT * min(inl, INLIER_SATURATION) / INLIER_SATURATION if inl >= 10 else 0.0
        cand = {"sku": idx.skus[i], "similarity": sim, "inliers": inl, "rank": sim + bonus}
        if best is None or cand["rank"] > best["rank"]:
            best = cand
    if best and (best["similarity"] >= s.image_match_min_similarity or best["inliers"] >= s.image_match_min_inliers):
        return best
    log.info("no confident image match for shop %s (best=%s)", shop_id, best)
    return None
