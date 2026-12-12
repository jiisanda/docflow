"""
A small HTTP client for OpenSearch and Elasticsearch.

Both expose the same REST endpoints for what DocFlow needs (create an index, index,
update, delete, search, delete-by-query), so one client serves both. Only the
authentication differs:

- basic auth (SEARCH_USERNAME / SEARCH_PASSWORD): local or self-hosted clusters
- API key (SEARCH_API_KEY): Elastic Cloud and Elasticsearch
- AWS SigV4 (SEARCH_AWS_SIGV4=true): AWS OpenSearch Service domains, signed with the
  AWS_* credentials and region the app already uses for S3
"""

import json
from typing import Any

import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from app.core.config import settings


class SearchUnavailable(Exception):
    """Search isn't configured, or the cluster couldn't be reached."""


class SearchClient:
    def __init__(self) -> None:
        self.base_url = settings.search_url.rstrip("/")
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            verify=settings.search_verify_tls,
            auth=(
                (settings.search_username, settings.search_password)
                if settings.search_username and not settings.search_aws_sigv4
                else None
            ),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def _headers(self, method: str, url: str, body: bytes | None) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if settings.search_api_key:
            headers["Authorization"] = f"ApiKey {settings.search_api_key}"
        if settings.search_aws_sigv4:
            request = AWSRequest(method=method, url=url, data=body, headers=headers)
            SigV4Auth(
                Credentials(settings.aws_access_key_id, settings.aws_secret_key),
                "es",
                settings.aws_region,
            ).add_auth(request)
            headers = dict(request.headers.items())
        return headers

    async def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        ok_statuses: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        """Send a request; returns the JSON body. Statuses in ok_statuses aren't errors."""
        if not self.enabled:
            raise SearchUnavailable("Search is not configured (SEARCH_URL is empty).")
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode() if body is not None else None
        try:
            response = await self._http.request(
                method, url, content=data, headers=self._headers(method, url, data)
            )
        except httpx.HTTPError as e:
            raise SearchUnavailable(f"Search cluster unreachable: {e}") from e
        if response.status_code >= 400 and response.status_code not in ok_statuses:
            raise SearchUnavailable(
                f"Search request {method} {path} failed: "
                f"{response.status_code} {response.text[:300]}"
            )
        return response.json() if response.content else {}


search_client = SearchClient()
