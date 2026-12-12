"""
Build the search index from what's in the database and storage.

Run it once after turning search on (to index files uploaded before), after changing
the index mapping (with --recreate), or whenever the index may have drifted.

    docker compose exec api python -m app.scripts.reindex
    docker compose exec api python -m app.scripts.reindex --recreate

Each document's text is re-extracted from storage. Documents in the trash are indexed
too (as deleted, so search skips them) so restoring one needs no re-extraction.
"""

import argparse
import asyncio

from sqlalchemy import select

from app.api.dependencies.repositories import get_key
from app.db.models import async_session
from app.db.repositories.documents.documents import DocumentRepository
from app.db.tables.documents.documents_metadata import DocumentMetadata
from app.search import index as search_index
from app.search.client import search_client
from app.search.extract import extract_text

CONCURRENCY = 4


async def _index_one(repo: DocumentRepository, doc: DocumentMetadata, gate) -> bool:
    async with gate:
        content = ""
        try:
            key = await get_key(s3_url=doc.s3_url)
            if key:
                data = await repo.get_s3_file_object_body(key=key)
                content = await asyncio.to_thread(
                    extract_text, data, doc.file_type, doc.name
                )
        # Missing object or storage hiccup: still index the name and tags.
        except Exception as e:
            print(f"  ! {doc.name}: couldn't read the file ({e}); indexed without text")
        await search_index.index_document(doc.id, content)
        return bool(content)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild the document search index.")
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="delete the index first (needed after changing its mapping)",
    )
    args = parser.parse_args()

    if not search_client.enabled:
        raise SystemExit("SEARCH_URL is not set; search is turned off.")

    if args.recreate:
        await search_client.request(
            "DELETE", f"/{search_index.INDEX}", ok_statuses=(404,)
        )
        print(f"Deleted index {search_index.INDEX}.")
    await search_index.ensure_index()

    async with async_session() as session:
        docs = (await session.execute(select(DocumentMetadata))).scalars().all()

    repo, gate = DocumentRepository(), asyncio.Semaphore(CONCURRENCY)
    with_text = await asyncio.gather(*(_index_one(repo, d, gate) for d in docs))
    print(
        f"Indexed {len(docs)} documents into {search_index.INDEX} "
        f"({sum(with_text)} with extracted text)."
    )


if __name__ == "__main__":
    asyncio.run(main())
