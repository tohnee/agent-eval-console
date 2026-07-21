import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ProviderConfig
from ..security import SecretBox, mask_secret
from ..settings import get_settings


PROVIDER_DEFAULTS = [
    {
        "slot": "gpt",
        "display_name": "GPT-5.6 Sol",
        "model_id": "gpt-5.6-sol",
        "api_base": "https://api.openai.com/v1",
        "api_protocol": "responses",
        "litellm_prefix": "openai",
        "api_key_env": "OPENAI_API_KEY",
        "reasoning_effort": "max",
        "input_price_per_million": 10.0,
        "output_price_per_million": 60.0,
    },
    {
        "slot": "glm",
        "display_name": "GLM 5.2",
        "model_id": "glm-5.2",
        "api_base": "https://api.z.ai/api/paas/v4",
        "api_protocol": "chat_completions",
        "litellm_prefix": "zai",
        "api_key_env": "ZAI_API_KEY",
        "reasoning_effort": "max",
    },
    {
        "slot": "kimi",
        "display_name": "Kimi K3",
        "model_id": "kimi-k3",
        "api_base": "https://api.moonshot.cn/v1",
        "api_protocol": "chat_completions",
        "litellm_prefix": "moonshot",
        "api_key_env": "MOONSHOT_API_KEY",
        "reasoning_effort": "max",
    },
    {
        "slot": "x",
        "display_name": "未知模型 X",
        "model_id": "model-x",
        "api_base": "https://api.example.com/v1",
        "api_protocol": "chat_completions",
        "litellm_prefix": "openai",
        "api_key_env": "OPENAI_API_KEY",
        "reasoning_effort": "max",
    },
]


@dataclass
class ConnectivityResult:
    ok: bool
    message: str
    latency_ms: int


def seed_provider_slots(session: Session) -> None:
    existing = set(session.scalars(select(ProviderConfig.slot)).all())
    for item in PROVIDER_DEFAULTS:
        if item["slot"] not in existing:
            session.add(ProviderConfig(**item))
    session.commit()


def provider_public_dict(provider: ProviderConfig, box: SecretBox | None = None) -> dict[str, Any]:
    key_state = "未配置"
    if provider.api_key_encrypted:
        if box:
            try:
                key_state = mask_secret(box.decrypt(provider.api_key_encrypted))
            except ValueError:
                key_state = "无法解密"
        else:
            key_state = "已配置"
    return {
        "id": provider.id,
        "slot": provider.slot,
        "display_name": provider.display_name,
        "model_id": provider.model_id,
        "api_base": provider.api_base,
        "api_protocol": provider.api_protocol,
        "litellm_prefix": provider.litellm_prefix,
        "api_key_env": provider.api_key_env,
        "reasoning_effort": provider.reasoning_effort,
        "extra_headers": json.loads(provider.extra_headers_json or "{}"),
        "input_price_per_million": provider.input_price_per_million,
        "output_price_per_million": provider.output_price_per_million,
        "enabled": provider.enabled,
        "key_state": key_state,
        "has_key": bool(provider.api_key_encrypted),
        "last_test_status": provider.last_test_status,
        "last_test_message": provider.last_test_message,
        "updated_at": provider.updated_at.isoformat(),
    }


async def test_connectivity(provider: ProviderConfig, api_key: str) -> ConnectivityResult:
    base = provider.api_base.rstrip("/")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        **json.loads(provider.extra_headers_json or "{}"),
    }
    if provider.api_protocol == "responses":
        url = f"{base}/responses"
        body: dict[str, Any] = {
            "model": provider.model_id,
            "input": "Reply with exactly: OK",
            "max_output_tokens": 24,
            "store": False,
            "reasoning": {"effort": "low"},
        }
    else:
        url = f"{base}/chat/completions"
        body = {
            "model": provider.model_id,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            "max_tokens": 24,
            "stream": False,
        }
        if provider.slot == "glm":
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = "low"

    try:
        start = time.monotonic()
        async with httpx.AsyncClient(timeout=45.0) as client:
            response = await client.post(url, headers=headers, json=body)
        latency_ms = int((time.monotonic() - start) * 1000)
        if response.is_success:
            return ConnectivityResult(True, f"HTTP {response.status_code} · 模型可调用", latency_ms)
        detail = response.text[:300].replace(api_key, "[redacted]")
        return ConnectivityResult(False, f"HTTP {response.status_code}: {detail}", latency_ms)
    except httpx.HTTPError as exc:
        # 异常时 latency_ms 仍有诊断价值（如 TimeoutException 的 45000ms 揭示
        # 超时阈值命中、ConnectError 的几十毫秒揭示 DNS 解析失败 vs 网络不可达）
        latency_ms = int((time.monotonic() - start) * 1000)
        return ConnectivityResult(False, f"连接失败: {type(exc).__name__}: {exc}", latency_ms)


def secret_box() -> SecretBox:
    return SecretBox(get_settings())

