"""
The document search index: mapping, keeping it in sync with the database, and queries.

The database stays the source of truth. Sync calls run as background tasks after a
change and re-read the document's row, so they're safe to repeat and never trust what
the request said. Search results are checked against the database again before they
are returned (see app/api/routes/documents/search.py), so an index that lags behind
can't show someone else's file or a deleted one.
"""

import asyncio
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.core.config import settings
from app.db.models import async_session
from app.db.tables.base_class import StatusEnum
from app.db.tables.documents.documents_metadata import DocumentMetadata
from app.logs.logger import docflow_logger
from app.search.client import SearchUnavailable, search_client
from app.search.extract import extract_text

INDEX = settings.search_index
# Private-use characters mark highlights: they can't occur in normal text, and the UI
# turns them into <mark> without ever treating the snippet as HTML.
HL_START, HL_END = "", ""

MAPPING: dict[str, Any] = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": settings.search_replicas,
    },
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "owner_id": {"type": "keyword"},
            # search_as_you_type: matches as you type ("quar" finds "quarterly").
            "name": {
                "type": "search_as_you_type",
                "fields": {"raw": {"type": "keyword"}},
            },
            "extension": {"type": "keyword"},
            "file_type": {"type": "keyword"},
            "status": {"type": "keyword"},
            "tags": {"type": "keyword", "fields": {"text": {"type": "text"}}},
            "categories": {"type": "keyword", "fields": {"text": {"type": "text"}}},
            "size": {"type": "long"},
            "created_at": {"type": "date"},
            # Standard analysis for any language, plus English stemming
            # ("reports" finds "report").
            "content": {
                "type": "text",
                "fields": {"en": {"type": "text", "analyzer": "english"}},
            },
        },
    },
}


def _status(value: Any) -> str:
    return value.value if isinstance(value, StatusEnum) else str(value)


def _fields(doc: DocumentMetadata) -> dict[str, Any]:
    name = doc.name or ""
    return {
        "owner_id": doc.owner_id,
        "name": name,
        "extension": name.rsplit(".", 1)[-1].lower() if "." in name else "",
        "file_type": doc.file_type,
        "status": _status(doc.status),
        "tags": doc.tags or [],
        "categories": doc.categories or [],
        "size": doc.size,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


_index_ready = False


async def ensure_index() -> None:
    """
    Create the index with its mapping if it doesn't exist. Cheap after the first call.
    Called before every write, so a cluster that came up after the API still gets the
    real mapping rather than one guessed from the first document indexed.
    """
    global _index_ready
    if _index_ready:
        return
    exists = await search_client.request("GET", f"/{INDEX}", ok_statuses=(404,))
    if INDEX not in exists:
        await search_client.request(
            "PUT",
            f"/{INDEX}",
            MAPPING,
            # Another worker may have created it first.
            ok_statuses=(400,),
        )
        docflow_logger.info(f"Created search index {INDEX}.")
    _index_ready = True


async def _load(doc_id: UUID | str) -> DocumentMetadata | None:
    async with async_session() as session:
        return (
            await session.execute(
                select(DocumentMetadata).where(DocumentMetadata.id == doc_id)
            )
        ).scalar_one_or_none()


async def index_document(doc_id: UUID | str, content: str) -> None:
    """Index a document with its extracted text (after upload or a new version)."""
    doc = await _load(doc_id)
    if doc is None:
        return
    await search_client.request(
        "PUT",
        f"/{INDEX}/_doc/{doc.id}?refresh=wait_for",
        {**_fields(doc), "content": content},
    )


async def index_upload(
    doc_id: UUID | str, data: bytes, file_type: str | None, name: str
) -> None:
    """After an upload: extract the text (off the event loop) and index the document."""
    content = await asyncio.to_thread(extract_text, data, file_type, name)
    await index_document(doc_id, content)


async def refresh_document(doc_id: UUID | str) -> None:
    """Bring a document's metadata up to date in the index (keeps its content)."""
    doc = await _load(doc_id)
    if doc is None:
        await search_client.request(
            "DELETE", f"/{INDEX}/_doc/{doc_id}?refresh=wait_for", ok_statuses=(404,)
        )
        return
    await search_client.request(
        "POST",
        f"/{INDEX}/_update/{doc.id}?refresh=wait_for",
        {"doc": _fields(doc), "doc_as_upsert": True},
    )


async def refresh_by_name(owner_id: str, name: str) -> None:
    """For routes that identify a file by name: refresh every row of the owner's with it."""
    async with async_session() as session:
        ids = (
            await session.execute(
                select(DocumentMetadata.id).where(
                    DocumentMetadata.owner_id == owner_id,
                    DocumentMetadata.name == name,
                )
            )
        ).scalars()
        ids = list(ids)
    for doc_id in ids:
        await refresh_document(doc_id)


async def remove_owner_trash(owner_id: str) -> None:
    """After the trash is emptied: drop the owner's deleted documents from the index."""
    await search_client.request(
        "POST",
        f"/{INDEX}/_delete_by_query?refresh=true",
        {
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"owner_id": owner_id}},
                        {"term": {"status": "deleted"}},
                    ]
                }
            }
        },
    )


async def run_sync(task, *args) -> None:
    """Run a sync step as a background task: search problems are logged, never raised."""
    if not search_client.enabled:
        return
    try:
        await ensure_index()
        await task(*args)
    except SearchUnavailable as e:
        docflow_logger.warning(f"Search index not updated ({task.__name__}): {e}")
    except Exception as e:  # a background task must never take the worker down
        docflow_logger.error(f"Search index sync failed ({task.__name__}): {e}")


async def search(
    owner_id: str,
    query: str,
    extension: str | None = None,
    status: str | None = None,
    tags: list[str] | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Returns {"total": n, "hits": [{"id", "score", "snippet", "name_highlight"}]}."""
    filters: list[dict[str, Any]] = [{"term": {"owner_id": owner_id}}]
    if extension:
        filters.append({"term": {"extension": extension.lower().lstrip(".")}})
    if status:
        filters.append({"term": {"status": status}})
    for tag in tags or []:
        filters.append({"term": {"tags": tag}})

    bool_query: dict[str, Any] = {
        "filter": filters,
        "must_not": [{"term": {"status": "deleted"}}],
    }
    body: dict[str, Any] = {"from": offset, "size": limit, "_source": False}

    if query.strip():
        bool_query["should"] = [
            # Names and tags count only when they contain every word, so a name that
            # shares one word with the query doesn't outrank a document matching all.
            {
                "multi_match": {
                    "query": query,
                    "type": "bool_prefix",
                    "fields": ["name", "name._2gram", "name._3gram"],
                    "operator": "and",
                    "boost": 3,
                }
            },
            {
                "multi_match": {
                    "query": query,
                    "fields": ["tags.text^2", "categories.text^2"],
                    "operator": "and",
                }
            },
            {
                "multi_match": {
                    "query": query,
                    "fields": ["content", "content.en"],
                    "type": "most_fields",
                }
            },
            # As-you-type in the text: "quar" finds "quarterly", weighted low.
            {"match_bool_prefix": {"content": {"query": query, "boost": 0.5}}},
            # Whole-phrase matches rank highest ("expense report" ~ "expense reports").
            {"match_phrase": {"content.en": {"query": query, "boost": 2}}},
        ]
        bool_query["minimum_should_match"] = 1
        body["highlight"] = {
            "pre_tags": [HL_START],
            "post_tags": [HL_END],
            "fields": {
                "content": {"fragment_size": 160, "number_of_fragments": 1},
                "content.en": {"fragment_size": 160, "number_of_fragments": 1},
                "name": {"number_of_fragments": 0},
            },
        }
    else:
        body["sort"] = [{"created_at": {"order": "desc"}}]

    body["query"] = {"bool": bool_query}
    await ensure_index()
    result = await search_client.request("POST", f"/{INDEX}/_search", body)

    hits = []
    for hit in result.get("hits", {}).get("hits", []):
        hl = hit.get("highlight", {})
        # The stemmed field also marks "reports" for "report", so prefer it.
        snippet = (hl.get("content.en") or hl.get("content") or [None])[0]
        hits.append(
            {
                "id": hit["_id"],
                "score": hit.get("_score"),
                "snippet": snippet,
                "name_highlight": (hl.get("name") or [None])[0],
            }
        )
    total = result.get("hits", {}).get("total", 0)
    return {
        "total": total["value"] if isinstance(total, dict) else total,
        "hits": hits,
    }
