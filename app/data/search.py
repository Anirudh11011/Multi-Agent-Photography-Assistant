"""Hybrid search: BM25 keyword search alongside vector search.

Embeddings match meaning well and exact strings badly. "a6700", "R6 II" and
"X-T5" are near-identical to an embedding model, yet to a photographer they are
different cameras with different menus. BM25 matches the literal token, so the
two searches fail in different places and are merged with Reciprocal Rank
Fusion (RRF), which needs only each list's ranks, not comparable scores.

The archive's relevance floor still gates vector hits. A keyword hit gets past
the floor only when it shares a *distinctive* term with the question: a model
code (letters and digits, such as "a6700" or "r5"). A match on ordinary words
like "camera" or "settings" can reorder results but never adds one, or every
question would match something and the floor would stop saving grader calls.

No Streamlit here and no extra dependency: BM25 is a few lines of arithmetic.
"""

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from langchain_core.documents import Document

# BM25 constants (the usual defaults) and the RRF damping constant.
K1, B = 1.5, 0.75
RRF_K = 60
# Fetched from each search before fusing, per result finally kept.
CANDIDATES_PER_RESULT = 3

_STOPWORDS = frozenset("""
a an and are as at be but by can do does for from how i if in into is it its me my
of on or should so that the their them then there these this to use using was what
when where which while who why will with would you your
""".split())
_COMPOUND = re.compile(r"[a-z0-9]+(?:[-./][a-z0-9]+)*")
# Lens, exposure and units carry digits too but are not model codes: 50mm, f2.8,
# iso800, 1/250, 4k, 60fps, 24-70.
_NOT_A_MODEL = re.compile(r"(?:\d+(?:mm|s|k|p|fps|ev|mp)|f\d.*|iso\d+|ev\d.*|[\d.]+)")


def tokenize(text: str) -> list[str]:
    """Lowercased terms. A hyphenated or dotted compound ("x-t5", "f/2.8") is kept
    both joined ("xt5") and split ("x", "t5"), so either spelling matches."""
    text = unicodedata.normalize("NFKC", text).lower()
    terms = []
    for compound in _COMPOUND.findall(text):
        parts = re.split(r"[-./]", compound)
        if len(parts) > 1:
            terms.append("".join(parts))
            parts = [p for p in parts if len(p) > 1]   # drop the "2" and "8" of f/2.8
        terms.extend(parts)
    return [t for t in terms if t not in _STOPWORDS]


def distinctive(terms) -> set[str]:
    """The model-code-like terms: letters and digits together, not a lens or exposure value."""
    return {t for t in terms
            if re.search(r"[a-z]", t) and re.search(r"\d", t) and not _NOT_A_MODEL.fullmatch(t)}


class KeywordIndex:
    """An in-memory BM25 index over a fixed list of texts."""

    def __init__(self, texts: list[str]):
        self.docs = [Counter(tokenize(t)) for t in texts]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_len = (sum(self.lengths) / len(self.lengths)) if self.docs else 0.0
        df = Counter(term for d in self.docs for term in d)
        n = len(self.docs)
        self.idf = {t: math.log((n - f + 0.5) / (f + 0.5) + 1) for t, f in df.items()}

    def __len__(self) -> int:
        return len(self.docs)

    def search(self, query: str, k: int) -> list[tuple[int, float, set[str]]]:
        """Top-k (position, score, matched terms) with a score above zero."""
        terms = set(tokenize(query))
        results = []
        for i, doc in enumerate(self.docs):
            matched = terms & doc.keys()
            if not matched:
                continue
            norm = K1 * (1 - B + B * self.lengths[i] / (self.avg_len or 1))
            score = sum(self.idf[t] * doc[t] * (K1 + 1) / (doc[t] + norm) for t in matched)
            results.append((i, score, matched))
        results.sort(key=lambda r: -r[1])
        return results[:k]


def rrf(*rankings: list) -> list:
    """Merge ranked lists of keys by Reciprocal Rank Fusion; best first."""
    scores: dict = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(scores, key=lambda key: -scores[key])


# ── The archive ──────────────────────────────────────────────
@dataclass
class Hit:
    doc: Document
    relevance: float | None = None       # vector score; None if keyword search found it alone
    keywords: set = field(default_factory=set)   # query terms it matched


class ArchiveSearch:
    """Hybrid search over the archive's ingested chunks.

    The keyword index is built once from the vector store's stored text, so it
    reflects the archive as it was when the graph was compiled: restart the app
    after ingesting new documents.
    """

    FILTER = {"type": "ingested_document"}

    def __init__(self, vector_store):
        self.vector_store = vector_store
        try:
            data = vector_store.get(where=self.FILTER, include=["documents", "metadatas"])
        except Exception:                          # a stub or an unreachable store
            data = {"ids": [], "documents": [], "metadatas": []}
        self.docs = [Document(page_content=text, metadata=meta or {}, id=doc_id)
                     for doc_id, text, meta in zip(data["ids"], data["documents"],
                                                   data["metadatas"])]
        self.keywords = KeywordIndex([d.page_content for d in self.docs])

    def search(self, query: str, k: int, floor: float) -> list[Hit]:
        """At most k hits: vector hits at or above `floor`, plus keyword hits that
        share a distinctive term with the query, ranked by RRF."""
        if not self.docs:
            # Empty archive (a fresh deploy): nothing to find, and no reason to load
            # the embedding model just to embed the question.
            return []
        n = k * CANDIDATES_PER_RESULT
        hits: dict[str, Hit] = {}

        vector_order = []
        for doc, score in self.vector_store.similarity_search_with_relevance_scores(
                query, k=n, filter=self.FILTER):
            if score is None or score < floor:
                continue
            key = doc.id or doc.page_content
            hits[key] = Hit(doc=doc, relevance=score)
            vector_order.append(key)

        wanted = distinctive(tokenize(query))
        keyword_order = []
        for position, _, matched in self.keywords.search(query, n):
            doc = self.docs[position]
            key = doc.id or doc.page_content
            if key in hits:
                hits[key].keywords = matched
            elif matched & wanted:
                hits[key] = Hit(doc=doc, keywords=matched)
            else:
                continue                           # ordinary words only: no hit of its own
            keyword_order.append(key)

        return [hits[key] for key in rrf(vector_order, keyword_order)[:k]]


def label(hit: Hit) -> str:
    """The trace and context header for one archive hit."""
    parts = ["built-in guide"]
    if hit.relevance is not None:
        parts.append(f"relevance {hit.relevance:.2f}")
    if hit.keywords:
        parts.append("keywords: " + ", ".join(sorted(hit.keywords)))
    return " · ".join(parts)


def rank_chunks(chunks: list[str], query: str, chunk_vectors, query_vector,
                limit: int) -> list[int]:
    """Positions of the best `limit` chunks of an attached file: cosine order and
    BM25 order, fused by RRF. No floor: the user attached these on purpose."""
    import numpy as np

    vecs = np.asarray(chunk_vectors, dtype=np.float32)
    q = np.asarray(query_vector, dtype=np.float32)
    vecs = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)
    q = q / (np.linalg.norm(q) + 1e-9)
    vector_order = [int(i) for i in np.argsort(-(vecs @ q))]
    keyword_order = [i for i, _, _ in KeywordIndex(chunks).search(query, len(chunks))]
    return rrf(vector_order, keyword_order)[:limit]
