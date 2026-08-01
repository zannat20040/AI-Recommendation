"""One-off migration (2026-08): copy every vector from PINECONE_API_KEY's
account (zannatulhema0110, about to become production) into
PINECONE_DEV_API_KEY's account (shanzidadisha1234, the new dev account),
index-by-index, for the same 3 real indexes (university, alumni,
approved-recommendations).

There's no built-in cross-account copy in Pinecone, so this pages through
every vector ID via list(), fetches full values+metadata via fetch(), and
upserts into the destination index under the SAME ids and metadata --
matching-eligible on both accounts afterward.

Read-only against the source: never deletes or modifies anything in the
source account. Safe to re-run (upsert is idempotent by id).

Usage:
    python scripts/migrate_pinecone_to_dev_account.py
"""

import os

from dotenv import load_dotenv
from pinecone import Pinecone

INDEX_NAMES = ["university", "alumni", "approved-recommendations"]
PAGE_SIZE = 100


def copy_index(source_pc: Pinecone, dest_pc: Pinecone, name: str) -> tuple[int, int]:
    source_idx = source_pc.Index(name)
    dest_idx = dest_pc.Index(name)

    copied = 0
    for page in source_idx.list(limit=PAGE_SIZE):
        ids = [item.id for item in page.vectors]
        if not ids:
            continue
        fetched = source_idx.fetch(ids=ids)
        vectors = [
            {
                "id": vec_id,
                "values": vector.values,
                "metadata": vector.metadata,
            }
            for vec_id, vector in fetched.vectors.items()
        ]
        dest_idx.upsert(vectors=vectors)
        copied += len(vectors)
        print(f"  [{name}] copied {copied} so far...")

    source_count = source_idx.describe_index_stats().total_vector_count
    dest_count = dest_idx.describe_index_stats().total_vector_count
    return source_count, dest_count


def main() -> None:
    load_dotenv()
    source_api_key = os.environ.get("PINECONE_API_KEY")
    dev_api_key = os.environ.get("PINECONE_DEV_API_KEY")
    if not source_api_key:
        raise SystemExit("PINECONE_API_KEY is not set in backend/.env")
    if not dev_api_key:
        raise SystemExit("PINECONE_DEV_API_KEY is not set in backend/.env")

    source_pc = Pinecone(api_key=source_api_key)
    dest_pc = Pinecone(api_key=dev_api_key)

    print("=== Pinecone cross-account vector copy ===")
    for name in INDEX_NAMES:
        print(f"\n--- {name} ---")
        source_count, dest_count = copy_index(source_pc, dest_pc, name)
        print(f"  source total_vector_count: {source_count}")
        print(f"  dest   total_vector_count: {dest_count}")


if __name__ == "__main__":
    main()
