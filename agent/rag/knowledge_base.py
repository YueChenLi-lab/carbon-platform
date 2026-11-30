"""Local, versioned BM25 + FAISS retrieval over Markdown excerpts."""
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import log
import json
import os
from pathlib import Path
import re
from threading import Lock

from agent.rag.embeddings import Embedder
from agent.rag.vector_index import flat_index

KNOWLEDGE_DIR = Path(__file__).with_name("knowledge")
CATEGORY_BY_FILE = {
    "waste_classification.md": "waste", "carbon_accounting.md": "carbon",
    "esg_sdg.md": "esg", "policy.md": "policy",
}


@dataclass(frozen=True)
class Chunk:
    doc_id: str
    chunk_id: str
    title: str
    section: str
    text: str
    category: str
    source: str
    version: str
    date: str | None
    verification: str
    visibility: str

    def citation(self):
        return asdict(self)


def _windows(body, size, overlap):
    while body:
        end = len(body)
        if end > size:
            end = max(body.rfind(mark, size // 2, size) + len(mark)
                      for mark in ("\n\n", "\n", "。", "；"))
            if end < size // 2:
                end = size
        yield body[:end].strip()
        if end == len(body):
            break
        body = body[max(1, end - overlap):].lstrip()


def _chunk_markdown(text, source, category, max_chars=350, overlap=48, metadata=None):
    if max_chars < 64 or not 0 <= overlap < max_chars // 2:
        raise ValueError("Invalid chunk size/overlap")
    metadata = metadata or {}
    title, section = Path(source).stem, []
    version = metadata.get("version") or sha256(text.encode()).hexdigest()[:12]
    doc_id = metadata.get("doc_id", Path(source).stem)
    chunks = []
    for part in re.split(r"(?m)(?=^#{1,6} )", text.strip()):
        lines = part.strip().splitlines()
        if not lines:
            continue
        heading = re.match(r"^(#{1,6}) (.+)$", lines[0])
        if heading:
            level, caption = len(heading[1]), heading[2].strip()
            if level == 1:
                title = caption
            section = [(depth, label) for depth, label in section if depth < level]
            section.append((level, caption))
            lines = lines[1:]
        label = " / ".join(name for depth, name in section if depth > 1) or title
        for passage in _windows("\n".join(lines).strip(), max_chars, overlap):
            if not passage:
                continue
            digest = sha256(f"{label}\n{passage}".encode()).hexdigest()[:16]
            chunks.append(Chunk(doc_id, f"{doc_id}:{digest}", title, label, passage, category,
                                metadata.get("source", source), version, metadata.get("date"),
                                metadata.get("verification", "unverified"),
                                metadata.get("visibility", "private")))
    return list({chunk.chunk_id: chunk for chunk in chunks}.values())


def tokens(text):
    """Han bigrams (unigrams only for isolated characters), Latin/numeric units."""
    out = []
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[.-][a-z0-9]+)*", text.casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            out.extend(word[i:i + 2] for i in range(max(1, len(word) - 1)))
        else:
            out.append(word)
    return out


class BM25:
    def __init__(self, texts):
        self.docs = [Counter(tokens(text)) for text in texts]
        self.lengths = [doc.total() for doc in self.docs]
        self.avg = sum(self.lengths) / max(len(self.docs), 1) or 1
        self.df = Counter(term for doc in self.docs for term in doc)

    def rank(self, query, allowed, limit):
        scores = []
        terms = {term: log(1 + (len(self.docs) - self.df[term] + .5) / (self.df[term] + .5))
                 for term in set(tokens(query)) if self.df[term]}
        for i in allowed:
            norm = 1.2 * (.25 + .75 * self.lengths[i] / self.avg)
            score = sum(weight * 2.2 * freq / (norm + freq)
                        for term, weight in terms.items() if (freq := self.docs[i][term]))
            if score > 0:
                scores.append((i, score))
        return sorted(scores, key=lambda row: (-row[1], row[0]))[:limit]


class KnowledgeBase:
    _instance = None
    _lock = Lock()

    def __init__(self, directory=KNOWLEDGE_DIR, *, enable_dense=None, reranker_path=None):
        self.chunks = []
        self.dense_enabled = (os.getenv("RAG_DENSE", "1") == "1") if enable_dense is None else enable_dense
        directory = Path(directory)
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_text("utf-8")) if manifest_path.exists() else {}
        for path in sorted(directory.glob("*.md")):
            self.chunks.extend(_chunk_markdown(
                path.read_text("utf-8"), path.name, CATEGORY_BY_FILE.get(path.name, "general"),
                int(os.getenv("RAG_CHUNK_SIZE", "350")), int(os.getenv("RAG_CHUNK_OVERLAP", "48")),
                manifest.get(path.name),
            ))
        self.fingerprint = sha256(json.dumps([c.citation() for c in self.chunks],
                                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.texts = [f"{c.title}\n{c.section}\n{c.text}" for c in self.chunks]
        self.bm25 = BM25(self.texts)
        self.index = None
        self.embedder = None
        if self.dense_enabled and self.chunks:
            self.embedder = Embedder.instance()
            vectors = self.embedder.encode(self.texts)
            self.index = flat_index(vectors)
        self.reranker = None
        path = reranker_path or os.getenv("RAG_RERANKER_PATH")
        if path:
            if not Path(path).is_dir():
                raise ValueError("RAG_RERANKER_PATH must point to local weights")
            from sentence_transformers import CrossEncoder
            self.reranker = CrossEncoder(path, local_files_only=True, device="cpu")
        self.predict_lock = Lock()
        self.mode = os.getenv("RAG_MODE", "hybrid" if self.embedder and not self.embedder.is_fallback else "bm25")

    @classmethod
    def instance(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def search(self, query, k=None, category=None, mode=None, *, public_only=False):
        mode = mode or self.mode
        k = k if k is not None else int(os.getenv("RAG_TOP_K", "4"))
        if mode not in {"bm25", "dense", "hybrid", "hybrid_rerank"} or not 1 <= k <= 50:
            raise ValueError("Unsupported retrieval configuration")
        if not self.chunks or not query.strip():
            return []
        allowed = {i for i, c in enumerate(self.chunks)
                   if (category is None or c.category == category)
                   and (not public_only or c.visibility == "public")}
        pool = max(k, int(os.getenv("RAG_CANDIDATE_K", "20")))
        lists = []
        if mode != "dense":
            lists.append(self.bm25.rank(query, sorted(allowed), pool))
        if mode != "bm25":
            if self.index is None:
                raise RuntimeError("Dense retrieval is disabled")
            scores, indices = self.index.search(self.embedder.encode([query]), len(self.chunks))
            default_floor = ".12" if self.embedder.is_fallback else ".50"
            floor = float(os.getenv("RAG_DENSE_MIN", default_floor))
            lists.append([(int(i), float(s)) for i, s in zip(indices[0], scores[0])
                          if i in allowed and s >= floor][:pool])
        fused = Counter()
        for ranking in lists:
            for rank, (index, _) in enumerate(ranking, 1):
                fused[index] += 1 / (60 + rank)
        ordered = sorted(fused, key=lambda i: (-fused[i], i))[:pool]
        if mode == "hybrid_rerank":
            if self.reranker is None:
                raise RuntimeError("Local cross encoder is unavailable")
            if ordered:
                with self.predict_lock:
                    scores = self.reranker.predict([(query, self.texts[i]) for i in ordered])
                ordered = [i for _, i in sorted(zip(scores, ordered), key=lambda row: -row[0])]
        return [self.chunks[i] for i in ordered[:k]]
