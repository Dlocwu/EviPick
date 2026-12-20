from __future__ import annotations

import os

from ..runtime.dotenv_loader import load_dotenv
from ..storage.mysql import initialize_mysql_schema
from ..vector.qdrant import QdrantVectorStore


def main() -> None:
    load_dotenv()
    mysql_url = os.environ.get("EVIPICK_MYSQL_URL", "").strip()
    if not mysql_url:
        raise SystemExit("EVIPICK_MYSQL_URL is required")

    initialize_mysql_schema(mysql_url)
    print("MySQL identity, session and memory tables are ready.")

    qdrant_url = os.environ.get("EVIPICK_QDRANT_URL", "").strip()
    if not qdrant_url:
        print("EVIPICK_QDRANT_URL is not configured; skipped vector collection.")
        return
    collection = os.environ.get("EVIPICK_QDRANT_COLLECTION", "evipick_memories").strip()
    dimension = int(os.environ.get("EVIPICK_EMBEDDING_DIMENSION", "1536"))
    QdrantVectorStore(
        qdrant_url,
        collection,
        dimension,
        api_key=os.environ.get("EVIPICK_QDRANT_API_KEY", "").strip(),
    ).ensure_collection()
    print("Qdrant collection %s is ready (dimension=%d)." % (collection, dimension))


if __name__ == "__main__":
    main()
