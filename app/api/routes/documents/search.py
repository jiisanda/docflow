from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth_utils import get_current_user
from app.api.dependencies.repositories import get_db
from app.core.exceptions import http_503
from app.db.tables.base_class import StatusEnum
from app.db.tables.documents.documents_metadata import DocumentMetadata
from app.schemas.auth.bands import TokenData
from app.schemas.documents.documents_metadata import DocumentMetadataRead
from app.search import index as search_index
from app.search.client import SearchUnavailable

router = APIRouter(tags=["Document Search"])


@router.get("", status_code=status.HTTP_200_OK, name="search_documents")
async def search_documents(
    q: str = Query(default="", max_length=200, description="Words to look for"),
    ext: str | None = Query(default=None, description="File extension, e.g. pdf"),
    visibility: str | None = Query(default=None, description="public, private, ..."),
    tags: str | None = Query(
        default=None, description="Comma-separated; all must match"
    ),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=1000),
    session: AsyncSession = Depends(get_db),
    user: TokenData = Depends(get_current_user),
) -> dict[str, Any]:
    """
    Full-text search over the user's own documents: names, tags, categories and the
    text inside PDFs, Word and text files. Results are ranked, with a snippet of the
    matching text. Highlights in `snippet` and `name_highlight` are wrapped in
    U+E000 ... U+E001.

    503 when search isn't configured or the cluster is down; clients can fall back to
    filtering the document list themselves.
    """
    try:
        found = await search_index.search(
            owner_id=user.id,
            query=q,
            extension=ext,
            status=visibility,
            tags=[t.strip() for t in tags.split(",") if t.strip()] if tags else None,
            limit=limit,
            offset=offset,
        )
    except SearchUnavailable as e:
        raise http_503(msg="Search is unavailable right now.") from e

    # The database decides what the user may see and what it's called now; the index
    # only decides what matched and in which order.
    ids = [hit["id"] for hit in found["hits"]]
    rows = (
        (
            await session.execute(
                select(DocumentMetadata).where(
                    DocumentMetadata.id.in_(ids),
                    DocumentMetadata.owner_id == user.id,
                    DocumentMetadata.status != StatusEnum.deleted,
                )
            )
        )
        .scalars()
        .all()
        if ids
        else []
    )
    by_id = {str(row.id): row for row in rows}

    results = []
    for hit in found["hits"]:
        row = by_id.get(hit["id"])
        if row is None:
            continue
        results.append(
            {
                "document": DocumentMetadataRead.model_validate(row),
                "score": hit["score"],
                "snippet": hit["snippet"],
                "name_highlight": hit["name_highlight"],
            }
        )
    return {"total": found["total"], "results": results}
