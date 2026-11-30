"""Deterministic hash vectors by default, or explicit local semantic weights."""
import hashlib
import os
from pathlib import Path
from threading import Lock

import numpy as np

EMBED_DIM = 1024


class _HashingFallbackEmbedder:
    def encode(self, texts, **kwargs):
        result = np.zeros((len(texts), EMBED_DIM), dtype="float32")
        for vec, text in zip(result, texts):
            text = text.strip().casefold()
            for n in (2, 3):
                for i in range(len(text) - n + 1):
                    gram = text[i:i+n].encode()
                    vec[int.from_bytes(hashlib.blake2b(gram, digest_size=8).digest(), "little") % EMBED_DIM] += 1
            norm = np.linalg.norm(vec)
            if norm:
                vec /= norm
        return result


class Embedder:
    _instance = None
    _lock = Lock()

    def __init__(self, model_path=None):
        path = model_path or os.getenv("RAG_EMBEDDING_PATH")
        self.is_fallback = not path
        self.backend = "hash-ngram-v2" if self.is_fallback else "local-semantic"
        self._encode_lock = Lock()
        if not path:
            self._model = _HashingFallbackEmbedder()
        else:
            if not Path(path).is_dir():
                raise ValueError("RAG_EMBEDDING_PATH must point to local weights")
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(path, local_files_only=True, device="cpu")

    @classmethod
    def instance(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def encode(self, texts):
        if isinstance(texts, str):
            texts = [texts]
        with self._encode_lock:
            result = self._model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
        return np.ascontiguousarray(result, dtype="float32")
