"""Attachment helpers: voice transcription, vision code extraction, product-image storage/embedding."""
from __future__ import annotations

import base64
import io
import logging
import re
import uuid
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.config import get_settings
from app.db import session_scope
from app.models import Product, ProductImage
from app.services import image_match
from app.services.agent import get_client

log = logging.getLogger(__name__)

ALLOWED_IMAGE_FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

VISION_PROMPT = (
    "Find the product code in this image.\n"
    "Just output the code. Nothing else.\nExample: MV001\n\n"
    'If there is no code in the image, just output "no_code".'
)


def transcribe_audio(data: bytes, content_type: str = "") -> str:
    ext = ".mp4"
    if "mpeg" in content_type or "mp3" in content_type:
        ext = ".mp3"
    elif "ogg" in content_type:
        ext = ".ogg"
    elif "wav" in content_type:
        ext = ".wav"
    elif "aac" in content_type:
        ext = ".aac"
    result = get_client().audio.transcriptions.create(
        model=get_settings().openai_transcribe_model, file=(f"voice{ext}", data))
    return (getattr(result, "text", "") or "").strip()


def read_code_from_image(data: bytes, content_type: str = "image/jpeg") -> str | None:
    """Ask the vision model for a product code printed in the image."""
    mime = content_type.split(";")[0] if content_type.startswith("image/") else "image/jpeg"
    b64 = base64.b64encode(data).decode()
    resp = get_client().chat.completions.create(
        model=get_settings().openai_vision_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": VISION_PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
    )
    out = (resp.choices[0].message.content or "").strip().strip('"').strip()
    if not out or "no_code" in out.lower() or len(out) > 40:
        return None
    return re.sub(r"\s+", "", out)


# ---------- product images ----------
def save_product_image(shop_id: int, data: bytes) -> str:
    """Validate & store an uploaded image. Returns path relative to the media dir."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Image is larger than 10 MB")
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
    except (UnidentifiedImageError, OSError) as e:
        raise ValueError("File is not a valid image") from e
    ext = ALLOWED_IMAGE_FORMATS.get(fmt or "")
    if not ext:
        raise ValueError(f"Unsupported image format {fmt}")
    rel = Path(f"shop_{shop_id}") / f"{uuid.uuid4().hex}{ext}"
    dest = get_settings().media_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel.as_posix()


def delete_media_file(rel_path: str) -> None:
    media = get_settings().media_dir.resolve()
    p = (media / rel_path).resolve()
    if media in p.parents and p.exists():
        p.unlink()


def embed_product_images(image_ids: list[int]) -> None:
    """Background task: compute DINOv2 embeddings for newly uploaded product images."""
    if not image_match.available() or not image_ids:
        return
    shop_ids = set()
    with session_scope() as db:
        for img in db.query(ProductImage).filter(ProductImage.id.in_(image_ids)).all():
            try:
                data = (get_settings().media_dir / img.path).read_bytes()
                img.embedding = image_match.embed_bytes(data)
                shop_ids.add(db.get(Product, img.product_id).shop_id)
            except Exception:
                log.exception("embedding failed for image %s", img.id)
    for sid in shop_ids:
        image_match.invalidate(sid)
