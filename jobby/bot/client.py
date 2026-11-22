"""Async HTTP client for Jobby's API, used by the Telegram bot.

The bot never opens the SQLite store or DuckDB itself. Everything goes through
the same ``/api`` routes the web UI uses, so the API process stays the single
writer and the resume worker keeps running in one place.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import httpx


class APIError(RuntimeError):
    """A failed API call. ``status == 0`` means the API could not be reached."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _job_id(value: Any) -> str:
    # Same encoding the web UI uses (encodeURIComponent).
    return quote(str(value), safe="")


def _detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text.strip() or f"HTTP {response.status_code}"
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail
        if isinstance(detail, list):
            messages = [
                str(item.get("msg"))
                for item in detail
                if isinstance(item, dict) and item.get("msg")
            ]
            if messages:
                return "; ".join(messages)
        if detail is not None:
            return json.dumps(detail, ensure_ascii=False)
    return response.text.strip() or f"HTTP {response.status_code}"


def _file_name(header: str | None) -> str | None:
    """Pull the file name out of a Content-Disposition header."""
    if not header:
        return None
    match = re.search(r"filename\*=UTF-8''([^;]+)", header, re.IGNORECASE)
    if match:
        return Path(unquote(match.group(1))).name
    match = re.search(r'filename="?([^";]+)"?', header, re.IGNORECASE)
    return Path(match.group(1)).name if match else None


class JobbyAPI:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=5.0), follow_redirects=True
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise APIError(
                0, f"Cannot reach the Jobby API at {self.base_url} ({type(exc).__name__}). Is it running?"
            ) from exc
        if response.status_code >= 400:
            raise APIError(response.status_code, _detail(response))
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise APIError(
                response.status_code, "The Jobby API returned a non-JSON response"
            ) from exc

    # -- pages ------------------------------------------------------------
    async def stats(self) -> dict[str, Any]:
        return await self._request("GET", "/stats")

    async def listings(self, limit: int = 1, offset: int = 0) -> dict[str, Any]:
        return await self._request(
            "GET", f"/listings?limit={int(limit)}&offset={int(offset)}"
        )

    async def queue(self) -> dict[str, Any]:
        return await self._request("GET", "/queue")

    # -- actions ----------------------------------------------------------
    async def reject(self, job_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/listings/{_job_id(job_id)}/reject")

    async def apply(self, job_id: str, *, force: bool = False) -> dict[str, Any]:
        return await self._request(
            "POST", f"/listings/{_job_id(job_id)}/apply", json={"force": bool(force)}
        )

    async def retry(self, job_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/queue/{_job_id(job_id)}/retry")

    async def mark_applied(self, job_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/listings/{_job_id(job_id)}/applied")

    async def resume_file(self, job_id: str) -> tuple[bytes, str | None]:
        url = f"{self.base_url}/resumes/{_job_id(job_id)}/file"
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as exc:
            raise APIError(
                0, f"Cannot reach the Jobby API at {self.base_url} ({type(exc).__name__}). Is it running?"
            ) from exc
        if response.status_code >= 400:
            raise APIError(response.status_code, _detail(response))
        return response.content, _file_name(response.headers.get("content-disposition"))
