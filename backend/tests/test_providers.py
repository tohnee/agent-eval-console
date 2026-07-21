"""test_connectivity 实测 latency_ms 回归测试（P2-8）。

原实现三个 return 分支都硬编码 ``latency_ms=0``，导致前端"上次测试延迟"
永远显示 0ms，无法用于诊断"挂了 45 秒超时"还是"DNS 解析失败 30ms"。
P2-8 用 ``time.monotonic()`` 包裹请求，三处分支都返回真实耗时。

测试覆盖：
1. 成功响应：200 → ok=True, latency_ms > 0
2. HTTP 错误响应：429 → ok=False, latency_ms > 0
3. 异常路径：TimeoutException → ok=False, latency_ms > 0
4. api_key 在错误 detail 中被脱敏
5. responses 协议命中 ``/responses`` URL
6. chat_completions 协议命中 ``/chat/completions`` URL
7. slot="glm" 的 body 含 ``thinking`` 字段
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.models import ProviderConfig
from app.services.providers import ConnectivityResult
from app.services.providers import test_connectivity as _test_connectivity


def _make_provider(**overrides: Any) -> ProviderConfig:
    """构造一个最小合法的 ProviderConfig，默认 chat_completions 协议。"""
    defaults = {
        "slot": "test",
        "display_name": "Test",
        "model_id": "test-model",
        "api_base": "https://api.example.com/v1",
        "api_protocol": "chat_completions",
        "litellm_prefix": "openai",
        "api_key_env": "TEST_API_KEY",
        "reasoning_effort": "low",
    }
    defaults.update(overrides)
    return ProviderConfig(**defaults)


# 所有 latency 测试都让 mock post 至少 sleep 5ms，确保 monotonic 时钟能测出
# 非零差值（瞬时 mock 在某些平台上 granularity 不足会测出 0ms）。
_LATENCY_SLEEP_SECONDS = 0.005


@asynccontextmanager
async def _fake_client(post_return: Any, *, sleep: float = 0.0):
    """伪造 httpx.AsyncClient，post() 返回指定值或抛指定异常。

    用法：``monkeypatch.setattr(providers.httpx, "AsyncClient", _fake_client(resp))``
    """
    client = MagicMock()

    async def _post(*args, **kwargs):
        if sleep > 0:
            await asyncio.sleep(sleep)
        return post_return

    client.post = _post
    yield client


@pytest.mark.asyncio
async def test_connectivity_success_returns_positive_latency(monkeypatch):
    """200 响应 → ok=True, latency_ms > 0（不再硬编码 0）。"""
    provider = _make_provider()
    response = httpx.Response(200, text="OK", request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(
        "app.services.providers.httpx.AsyncClient",
        lambda **kwargs: _fake_client(response, sleep=_LATENCY_SLEEP_SECONDS),
    )

    result = await _test_connectivity(provider, "sk-test")

    assert result.ok is True
    assert result.latency_ms > 0, "成功响应的 latency_ms 必须为正数"
    assert "HTTP 200" in result.message


@pytest.mark.asyncio
async def test_connectivity_http_error_returns_positive_latency(monkeypatch):
    """429 响应 → ok=False, latency_ms > 0。"""
    provider = _make_provider()
    response = httpx.Response(
        429, text="rate limited", request=httpx.Request("POST", "https://x")
    )
    monkeypatch.setattr(
        "app.services.providers.httpx.AsyncClient",
        lambda **kwargs: _fake_client(response, sleep=_LATENCY_SLEEP_SECONDS),
    )

    result = await _test_connectivity(provider, "sk-test")

    assert result.ok is False
    assert result.latency_ms > 0, "HTTP 错误响应的 latency_ms 必须为正数"
    assert "HTTP 429" in result.message


@pytest.mark.asyncio
async def test_connectivity_exception_returns_positive_latency(monkeypatch):
    """TimeoutException → ok=False, latency_ms > 0（异常路径也要实测耗时）。"""
    provider = _make_provider()

    @asynccontextmanager
    async def _client_that_raises(**kwargs):
        client = MagicMock()

        async def _post(*args, **post_kwargs):
            await asyncio.sleep(_LATENCY_SLEEP_SECONDS)
            raise httpx.ReadTimeout(
                "read timeout", request=httpx.Request("POST", "https://x")
            )

        client.post = _post
        yield client

    monkeypatch.setattr("app.services.providers.httpx.AsyncClient", _client_that_raises)

    result = await _test_connectivity(provider, "sk-test")

    assert result.ok is False
    assert result.latency_ms > 0, "异常路径的 latency_ms 必须为正数"
    assert "ReadTimeout" in result.message


@pytest.mark.asyncio
async def test_connectivity_redacts_api_key_in_error_detail(monkeypatch):
    """4xx 响应 body 含 api_key 明文时，detail 必须替换为 [redacted]。"""
    provider = _make_provider()
    api_key = "sk-super-secret-key-12345"
    response = httpx.Response(
        401,
        text=f"Unauthorized: invalid key {api_key}",
        request=httpx.Request("POST", "https://x"),
    )
    monkeypatch.setattr(
        "app.services.providers.httpx.AsyncClient",
        lambda **kwargs: _fake_client(response),
    )

    result = await _test_connectivity(provider, api_key)

    assert result.ok is False
    assert api_key not in result.message, "api_key 明文不能出现在错误 detail 中"
    assert "[redacted]" in result.message


@pytest.mark.asyncio
async def test_connectivity_responses_protocol_hits_responses_url(monkeypatch):
    """api_protocol='responses' 时 URL 必须是 ``/responses``。"""
    provider = _make_provider(api_protocol="responses")
    captured: dict[str, Any] = {}

    @asynccontextmanager
    async def _capturing_client(**kwargs):
        client = MagicMock()

        async def _post(url, **post_kwargs):
            captured["url"] = url
            captured["body"] = post_kwargs.get("json", {})
            return httpx.Response(200, text="OK", request=httpx.Request("POST", url))

        client.post = _post
        yield client

    monkeypatch.setattr("app.services.providers.httpx.AsyncClient", _capturing_client)

    await _test_connectivity(provider, "sk-test")

    assert captured["url"].endswith("/responses"), (
        f"responses 协议应 POST 到 /responses，实际: {captured['url']}"
    )
    assert captured["body"]["model"] == "test-model"
    assert "input" in captured["body"], "responses 协议 body 必须含 input 字段"


@pytest.mark.asyncio
async def test_connectivity_chat_completions_protocol_hits_chat_url(monkeypatch):
    """api_protocol='chat_completions' 时 URL 必须是 ``/chat/completions``。"""
    provider = _make_provider(api_protocol="chat_completions")
    captured: dict[str, Any] = {}

    @asynccontextmanager
    async def _capturing_client(**kwargs):
        client = MagicMock()

        async def _post(url, **post_kwargs):
            captured["url"] = url
            captured["body"] = post_kwargs.get("json", {})
            return httpx.Response(200, text="OK", request=httpx.Request("POST", url))

        client.post = _post
        yield client

    monkeypatch.setattr("app.services.providers.httpx.AsyncClient", _capturing_client)

    await _test_connectivity(provider, "sk-test")

    assert captured["url"].endswith("/chat/completions"), (
        f"chat_completions 协议应 POST 到 /chat/completions，实际: {captured['url']}"
    )
    assert captured["body"]["model"] == "test-model"
    assert "messages" in captured["body"], "chat_completions 协议 body 必须含 messages 字段"


@pytest.mark.asyncio
async def test_connectivity_glm_includes_thinking_field(monkeypatch):
    """slot='glm' 时 body 必须含 ``thinking.type='enabled'`` 与 ``reasoning_effort='low'``。"""
    provider = _make_provider(slot="glm", api_protocol="chat_completions")
    captured: dict[str, Any] = {}

    @asynccontextmanager
    async def _capturing_client(**kwargs):
        client = MagicMock()

        async def _post(url, **post_kwargs):
            captured["body"] = post_kwargs.get("json", {})
            return httpx.Response(200, text="OK", request=httpx.Request("POST", url))

        client.post = _post
        yield client

    monkeypatch.setattr("app.services.providers.httpx.AsyncClient", _capturing_client)

    await _test_connectivity(provider, "sk-test")

    assert captured["body"].get("thinking") == {"type": "enabled"}, (
        f"glm slot 应在 body 中注入 thinking.type=enabled，实际 body: {captured['body']}"
    )
    assert captured["body"].get("reasoning_effort") == "low"


@pytest.mark.asyncio
async def test_connectivity_non_glm_slot_does_not_include_thinking_field(monkeypatch):
    """非 glm slot 时 body 不应包含 thinking 字段。"""
    provider = _make_provider(slot="kimi", api_protocol="chat_completions")
    captured: dict[str, Any] = {}

    @asynccontextmanager
    async def _capturing_client(**kwargs):
        client = MagicMock()

        async def _post(url, **post_kwargs):
            captured["body"] = post_kwargs.get("json", {})
            return httpx.Response(200, text="OK", request=httpx.Request("POST", url))

        client.post = _post
        yield client

    monkeypatch.setattr("app.services.providers.httpx.AsyncClient", _capturing_client)

    await _test_connectivity(provider, "sk-test")

    assert "thinking" not in captured["body"], (
        f"非 glm slot 不应注入 thinking 字段，实际 body: {captured['body']}"
    )


@pytest.mark.asyncio
async def test_connectivity_latency_monotonic_non_negative(monkeypatch):
    """latency_ms 必须为非负整数（即便 mock 几乎瞬时完成）。"""
    provider = _make_provider()
    response = httpx.Response(200, text="OK", request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(
        "app.services.providers.httpx.AsyncClient",
        lambda **kwargs: _fake_client(response),
    )

    result = await _test_connectivity(provider, "sk-test")

    assert isinstance(result.latency_ms, int)
    assert result.latency_ms >= 0
