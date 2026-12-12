import asyncio
from typing import Any
from urllib.parse import quote

import boto3
from botocore.config import Config

from app.core.config import settings

# Long enough to start a download, short enough that a leaked link soon goes stale.
DOWNLOAD_URL_TTL_SECONDS = 300


def _build_signer():
    config: dict[str, Any] = {
        "aws_access_key_id": settings.aws_access_key_id,
        "aws_secret_access_key": settings.aws_secret_key,
        "region_name": settings.aws_region,
    }
    if endpoint := settings.s3_public_endpoint_url or settings.s3_endpoint_url:
        config["endpoint_url"] = endpoint
    return boto3.client(
        "s3",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        **config,
    )


signer = _build_signer()


def attachment_disposition(filename: str) -> str:
    """Content-Disposition that saves as `filename`, Unicode-safe (RFC 6266/5987)."""
    ascii_fallback = (
        filename.encode("ascii", "replace").decode().replace('"', "").replace("?", "_")
    )
    return (
        f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"
    )


async def presigned_get_url(
    key: str, expires_in: int = 3600, download_as: str | None = None
) -> str:
    """A GET URL for `key`. With `download_as`, browsers save it under that name."""
    params = {"Bucket": settings.s3_bucket, "Key": key}
    if download_as:
        params["ResponseContentDisposition"] = attachment_disposition(download_as)
    return await asyncio.to_thread(
        signer.generate_presigned_url,
        "get_object",
        Params=params,
        ExpiresIn=expires_in,
    )
