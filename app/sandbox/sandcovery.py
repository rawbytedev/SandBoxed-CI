from __future__ import annotations

import uuid
from typing import Any

import httpx

from app.config import settings
from app.sandbox.base import ExecResult, SandboxInfo


class SandcoveryProvider:
    """Sandcovery REST API implementation of the SandboxProvider interface."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        slug: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = api_key or settings.sandcovery_api_key
        self.base_url = (base_url or settings.sandcovery_base_url).rstrip("/")
        self.slug = slug or settings.sandcovery_slug
        self.timeout = timeout
        if not self.api_key:
            raise ValueError("SANDCOVERY_API_KEY is required")

    def _headers(self, *, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.request(
                method,
                url,
                headers=self._headers(idempotency_key=idempotency_key),
                json=json,
            )
        if resp.status_code >= 400:
            # Include the response body: raise_for_status() hides it, which
            # makes provider-side failures hard to diagnose.
            raise RuntimeError(
                f"Sandcovery API error {resp.status_code} on {method} {path}: {resp.text[:1000]}"
            )
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError as e:
            raise RuntimeError(f"Sandcovery returned invalid JSON on {method} {path}: {e}") from e

    async def create(self, *, ttl_seconds: int | None = None) -> SandboxInfo:
        payload = {
            "slug": self.slug,
            "ttl_seconds": ttl_seconds or settings.sandcovery_ttl_seconds,
        }
        data = await self._request(
            "POST",
            "/sandboxes",
            json=payload,
            idempotency_key=f"sbci-{uuid.uuid4()}",
        )
        if not data.get("id"):
            raise RuntimeError(f"Sandcovery create response missing sandbox id: {str(data)[:500]}")
        return SandboxInfo(
            id=data["id"],
            provider=data.get("provider", "sandcovery"),
            status=data.get("status", "unknown"),
            raw=data,
        )

    async def exec(self, sandbox_id: str, command: str, *, timeout_seconds: int | None = None) -> ExecResult:
        payload: dict[str, Any] = {"command": command}
        if timeout_seconds is not None:
            payload["timeout_seconds"] = timeout_seconds
        data = await self._request("POST", f"/sandboxes/{sandbox_id}/exec", json=payload)
        try:
            exit_code = int(data.get("exit_code", -1))
        except (TypeError, ValueError):
            exit_code = -1
        return ExecResult(
            exit_code=exit_code,
            stdout=data.get("stdout", "") or "",
            stderr=data.get("stderr", "") or "",
            duration_ms=data.get("duration_ms"),
            raw=data,
        )

    async def destroy(self, sandbox_id: str) -> None:
        await self._request("DELETE", f"/sandboxes/{sandbox_id}")

    async def get(self, sandbox_id: str) -> SandboxInfo:
        data = await self._request("GET", f"/sandboxes/{sandbox_id}")
        return SandboxInfo(
            id=data["id"],
            provider=data.get("provider", "sandcovery"),
            status=data.get("status", "unknown"),
            raw=data,
        )
