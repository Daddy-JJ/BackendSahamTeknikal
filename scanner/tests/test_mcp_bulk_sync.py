"""Unit tests for McpClient retry, Retry-After handling, and rate-limit resilience."""

import asyncio
import json

import httpx
import pytest

from idx_scanner import mcp_bulk_sync
from idx_scanner.mcp_bulk_sync import McpClient


def test_mcp_client_retries_429_with_retry_after(monkeypatch):
    sleep_calls = []

    async def fake_sleep(delay):
        sleep_calls.append(delay)

    monkeypatch.setattr(mcp_bulk_sync.asyncio, "sleep", fake_sleep)

    attempts = {"count": 0}

    def handler(request):
        attempts["count"] += 1
        if attempts["count"] <= 5:
            return httpx.Response(
                429,
                headers={"Retry-After": "3"},
                json={"error": "rate limited"},
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]},
            },
            request=request,
        )

    async def run():
        transport = httpx.MockTransport(handler)
        mcp = McpClient(url="https://example.test/mcp", token="test-token")
        async with httpx.AsyncClient(transport=transport) as client:
            return await mcp.call_tool(client, "get_service_status", {})

    res = asyncio.run(run())
    assert res == {"ok": True}
    assert attempts["count"] == 6
    assert len(sleep_calls) >= 5
    assert sleep_calls[0] == pytest.approx(3.5)


def test_mcp_client_does_not_retry_non_retryable_4xx(monkeypatch):
    sleep_calls = []

    async def fake_sleep(delay):
        sleep_calls.append(delay)

    monkeypatch.setattr(mcp_bulk_sync.asyncio, "sleep", fake_sleep)

    attempts = {"count": 0}

    def handler(request):
        attempts["count"] += 1
        return httpx.Response(401, json={"error": "unauthorized"}, request=request)

    async def run():
        transport = httpx.MockTransport(handler)
        mcp = McpClient(url="https://example.test/mcp", token="test-token")
        async with httpx.AsyncClient(transport=transport) as client:
            await mcp.call_tool(client, "get_service_status", {})

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(run())

    assert attempts["count"] == 1
    assert sleep_calls == []


def test_retry_delay_exponential_fallback():
    req = httpx.Request("POST", "https://example.test/mcp")
    resp_no_header = httpx.Response(429, request=req)
    resp_bad_header = httpx.Response(429, headers={"Retry-After": "invalid"}, request=req)

    assert McpClient._retry_delay(resp_no_header, 0) == 2.0
    assert McpClient._retry_delay(resp_no_header, 1) == 4.0
    assert McpClient._retry_delay(resp_no_header, 4) == 30.0
    assert McpClient._retry_delay(resp_bad_header, 2) == 8.0
