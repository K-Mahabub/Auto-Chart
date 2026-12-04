"""Image matching engine: DINOv2 embeddings + SIFT/RANSAC re-ranking."""

import os

import cv2
import numpy as np
import torch
from PIL import Image, ImageOps
from transformers import AutoImageProcessor, AutoModel

MODEL_NAME = "facebook/dinov2-base"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".gif"}
RERANK_TOP = 10        # how many embedding candidates get geometric verification
INLIER_SATURATION = 50  # inlier count at which the geometric bonus maxes out
INLIER_WEIGHT = 0.5     # max score bonus from geometric verification


def load_image(path):
    """Open an image as RGB, respecting EXIF orientation."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


class ImageMatcher:
    def __init__(self, folder, index_file="img_index.npz"):
        self.folder = folder
        self.index_file = index_file
        self.processor = None
        self.model = None
        self.paths = []
        self.mtimes = []
        self.vectors = np.zeros((0, 768), dtype=np.float32)
        self.sift = cv2.SIFT.create(nfeatures=2000)
        self._sift_cache = {}

    # ---------- model ----------
    def load_model(self):
        if self.model is None:
            torch.set_num_threads(max(1, os.cpu_count() or 1))
            self.processor = AutoImageProcessor.from_pretrained(MODEL_NAME)
            self.model = AutoModel.from_pretrained(MODEL_NAME).eval()

    @torch.no_grad()
    def embed_images(self, images):
        """Return L2-normalized embeddings (original + flipped averaged)."""
        self.load_model()
        assert self.processor is not None and self.model is not None
        flipped = [ImageOps.mirror(im) for im in images]
        inputs = self.processor(images=images + flipped, return_tensors="pt")
        out = self.model(**inputs)
        # CLS token concatenated with mean of patch tokens -> richer descriptor
        cls = out.last_hidden_state[:, 0]
        patch = out.last_hidden_state[:, 1:].mean(dim=1)
        feats = torch.nn.functional.normalize(cls, dim=-1) + torch.nn.functional.normalize(patch, dim=-1)
        n = len(images)
        feats = feats[:n] + feats[n:]
        feats = torch.nn.functional.normalize(feats, dim=-1)
        return feats.cpu().numpy().astype(np.float32)

    def embed(self, path):
        return self.embed_images([load_image(path)])[0]

    # ---------- index ----------
    def _list_folder(self):
        files = []
        for root, _, names in os.walk(self.folder):
            for name in sorted(names):
                if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
                    files.append(os.path.join(root, name))
        return files

    def _load_cache(self):
        if not os.path.exists(self.index_file):
            return {}
        try:
            data = np.load(self.index_file, allow_pickle=False)
            if data["vectors"].shape[1:] != self.vectors.shape[1:] or str(data["model"]) != MODEL_NAME:
                return {}
            return {p: (m, v) for p, m, v in zip(data["paths"], data["mtimes"], data["vectors"])}
        except Exception:
            return {}

    def build_index(self, progress=None, force=False, batch_size=8):
        """Embed every image in the folder, reusing cached vectors when unchanged.

        progress(done, total, message) is called while indexing.
        """
        cache = {} if force else self._load_cache()
        files = self._list_folder()
        paths, mtimes, vectors, todo = [], [], [], []

        for f in files:
            mtime = os.path.getmtime(f)
            hit = cache.get(f)
            if hit is not None and abs(float(hit[0]) - mtime) < 1e-6:
                paths.append(f); mtimes.append(mtime); vectors.append(hit[1])
            else:
                todo.append((f, mtime))

        total = len(todo)
        for i in range(0, total, batch_size):
            chunk = todo[i:i + batch_size]
            imgs, ok = [], []
            for f, m in chunk:
                try:
                    imgs.append(load_image(f)); ok.append((f, m))
                except Exception as e:
                    print(f"Skipping unreadable image {f}: {e}")
            if imgs:
                vecs = self.embed_images(imgs)
                for (f, m), v in zip(ok, vecs):
                    paths.append(f); mtimes.append(m); vectors.append(v)
            if progress:
                progress(min(i + batch_size, total), total, f"Indexing {min(i + batch_size, total)}/{total}")

        self.paths = paths
        self.mtimes = mtimes
        self.vectors = np.stack(vectors).astype(np.float32) if vectors else np.zeros((0, 768), np.float32)
        self._sift_cache.clear()
        np.savez(self.index_file, paths=np.array(paths, dtype=str), mtimes=np.array(mtimes),
                 vectors=self.vectors, model=np.array(MODEL_NAME))
        return len(paths)

    # ---------- geometric verification ----------
    def _compute_sift(self, path):
        img = np.array(load_image(path).convert("L"))
        scale = 800 / max(img.shape)
        if scale < 1:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        return self.sift.detectAndCompute(img, None)

    def _sift_features(self, path):
        if path not in self._sift_cache:
            self._sift_cache[path] = self._compute_sift(path)
        return self._sift_cache[path]

    def _inliers(self, q_feats, path):
        kq, dq = q_feats
        kc, dc = self._sift_features(path)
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

    # ---------- search ----------
    def search(self, query_path, k=5):
        """Return list of dicts: path, score (0-100), similarity, inliers."""
        if len(self.paths) == 0:
            return []
        q = self.embed(query_path)
        sims = self.vectors @ q
        top = np.argsort(-sims)[:max(k, RERANK_TOP)]

        q_feats = self._compute_sift(query_path)
        results = []
        for idx in top:
            path = self.paths[idx]
            sim = float(sims[idx])
            try:
                inl = self._inliers(q_feats, path)
            except Exception:
                inl = 0
            bonus = INLIER_WEIGHT * min(inl, INLIER_SATURATION) / INLIER_SATURATION if inl >= 10 else 0.0
            results.append({"path": path, "similarity": sim, "inliers": inl, "rank_score": sim + bonus})

        results.sort(key=lambda r: -r["rank_score"])
        for r in results:
            # human-friendly confidence: cosine similarity mapped to 0-100, boosted by geometric match
            r["score"] = round(min(100.0, max(0.0, r["similarity"]) * 100 + (r["rank_score"] - r["similarity"]) * 40), 1)
        return results[:k]
