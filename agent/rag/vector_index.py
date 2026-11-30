"""Exact cosine search over normalized vectors, with the legacy NumPy fallback."""
from functools import lru_cache
import logging
import os

import numpy as np


@lru_cache(maxsize=1)
def faiss_module():
    if os.getenv("RAG_VECTOR_INDEX") == "numpy":
        return None
    try:
        import faiss
    except ImportError:
        logging.getLogger("uvicorn.error").warning("FAISS unavailable, using NumPy exact search")
        return None
    return faiss


class NumpyIndex:
    def __init__(self, vectors):
        self.vectors = vectors

    def search(self, queries, k):
        similarity = queries @ self.vectors.T
        indices = np.argsort(-similarity, axis=1, kind="stable")[:, :k]
        return np.take_along_axis(similarity, indices, axis=1), indices


def flat_index(vectors):
    faiss = faiss_module()
    if faiss is None:
        return NumpyIndex(vectors)
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors)
    return index
