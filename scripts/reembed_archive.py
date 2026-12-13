"""Copy the archive into the current embedding model's collection.

Vectors from different embedding models cannot be compared, so changing
EMBED_MODEL (app/data/embeddings.py) needs every chunk embedded again. This reads
the chunk texts, metadata and ids already stored in an older collection and
writes them to the current one. The source documents themselves are not needed,
which matters when they are no longer on disk.

Only chunks with type "ingested_document" are copied: the app never reads
anything else (the demo chatbot's old user_input / agent*_analysis entries are
left behind).

    python scripts/reembed_archive.py                         # from multi_agent_collection
    python scripts/reembed_archive.py --source old_collection
    python scripts/reembed_archive.py --drop-source           # delete the old one afterwards
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import chromadb  # noqa: E402

from app.data.embeddings import COLLECTION, EMBED_MODEL, PERSIST_DIR, open_vector_store  # noqa: E402

BATCH = 100


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", default="multi_agent_collection",
                        help="collection to copy from (default: multi_agent_collection)")
    parser.add_argument("--drop-source", action="store_true",
                        help="delete the source collection after a successful copy")
    args = parser.parse_args()

    if args.source == COLLECTION:
        sys.exit(f"--source is already the current collection ({COLLECTION}).")

    client = chromadb.PersistentClient(path=PERSIST_DIR)
    names = [c.name for c in client.list_collections()]
    if args.source not in names:
        sys.exit(f"No collection named {args.source!r} in {PERSIST_DIR}. Found: {names}")

    # Reading needs no embedding model: only the stored text and metadata.
    old = client.get_collection(args.source)
    data = old.get(where={"type": "ingested_document"}, include=["documents", "metadatas"])
    ids, texts, metas = data["ids"], data["documents"], data["metadatas"]
    print(f"{len(ids)} ingested chunk(s) in {args.source!r} "
          f"(of {old.count()} entries in total)")
    if not ids:
        sys.exit("Nothing to copy.")

    print(f"Embedding with {EMBED_MODEL} into {COLLECTION!r}…")
    store = open_vector_store()
    for i in range(0, len(ids), BATCH):
        # Same ids as the source, so running this twice overwrites, never duplicates.
        store.add_texts(texts=texts[i:i + BATCH], metadatas=metas[i:i + BATCH],
                        ids=ids[i:i + BATCH])
        print(f"  stored {min(i + BATCH, len(ids))}/{len(ids)}")

    if args.drop_source:
        client.delete_collection(args.source)
        print(f"Deleted {args.source!r}.")
    print("Done.")


if __name__ == "__main__":
    main()
