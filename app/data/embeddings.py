"""The embedding model and the archive's vector store.

Embeddings run on ONNX Runtime through fastembed: no PyTorch, no
sentence-transformers. The model is BAAI/bge-small-en-v1.5 (384 dimensions,
~67 MB), downloaded on first use into .cache/fastembed/ in the project folder.

The collection name carries the model name. Vectors from two models cannot be
compared, so changing EMBED_MODEL means a new collection and a re-embed
(scripts/reembed_archive.py), never a mix of both in one collection.

Used by the app (resources.py), the ingestion CLI, the re-embed script and the
evals, so all of them agree on the model, the collection and the distance.
"""

import os
import tempfile
from pathlib import Path

from langchain_core.embeddings import Embeddings

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
# Resolved from this file, not the working directory, so `streamlit run` from
# another folder still opens the same archive.
PERSIST_DIR = str(PROJECT_ROOT / "chroma_langchain_db")
COLLECTION = "guides_bge_small_en_v1_5"
# Cosine distance, so a relevance score is simply the cosine similarity
# (1 - distance) and RELEVANCE_FLOOR reads as one.
COLLECTION_METADATA = {"hnsw:space": "cosine"}


def _cache_dir() -> Path:
    """Where the ONNX model is downloaded: FASTEMBED_CACHE_PATH if set, else
    .cache/fastembed in the project, else the temp folder if the project folder
    is read-only on the host."""
    if os.getenv("FASTEMBED_CACHE_PATH"):
        return Path(os.environ["FASTEMBED_CACHE_PATH"])
    folder = PROJECT_ROOT / ".cache" / "fastembed"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    except OSError:
        return Path(tempfile.gettempdir()) / "fastembed"


class Embedder(Embeddings):
    """LangChain Embeddings over a fastembed ONNX model.

    The model is loaded (and on a fresh host, downloaded) on the first embed, not
    when this object is created. An app whose archive is empty and whose users
    attach nothing large never loads it at all.
    """

    def __init__(self, model_name: str = EMBED_MODEL):
        self.model_name = model_name
        self._model = None

    @property
    def model(self):
        if self._model is None:
            from fastembed import TextEmbedding      # imported here: loading it is the slow part

            self._model = TextEmbedding(model_name=self.model_name,
                                        cache_dir=str(_cache_dir()))
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self.model.passage_embed(list(texts))]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(text))).tolist()


def open_vector_store(embeddings: Embeddings | None = None):
    """The archive's Chroma collection, created empty if it does not exist yet."""
    from langchain_chroma import Chroma

    return Chroma(
        collection_name=COLLECTION,
        embedding_function=embeddings or Embedder(),
        persist_directory=PERSIST_DIR,
        collection_metadata=COLLECTION_METADATA,
    )
