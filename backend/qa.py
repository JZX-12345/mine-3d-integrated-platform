"""可选模型只选择受支持的问题类型，数值始终由本地成果计算。"""
import json
import logging
import os
from typing import Any

import httpx

from .topics import Snapshot

logger = logging.getLogger(__name__)
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"


class DeepSeekClient:
    """DeepSeek 官方 API 客户端；未配置后端密钥时禁用，不发任何网络请求。"""

    def __init__(
        self,
        api_key: str = "",
        model: str = DEFAULT_DEEPSEEK_MODEL,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.model = (model or DEFAULT_DEEPSEEK_MODEL).strip() or DEFAULT_DEEPSEEK_MODEL
        try:
            self.timeout = max(1.0, float(timeout))
        except (TypeError, ValueError):
            self.timeout = 30.0
        self.enabled = bool(self._api_key)
        # 仅测试注入 httpx.MockTransport；生产环境固定直连官方地址。
        self._transport = transport

    @classmethod
    def from_env(cls) -> "DeepSeekClient":
        api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        model = os.getenv("DEEPSEEK_MODEL", "").strip() or DEFAULT_DEEPSEEK_MODEL
        timeout_raw = os.getenv("DEEPSEEK_TIMEOUT", "30")
        try:
            timeout = float(timeout_raw)
        except ValueError:
            timeout = 30.0
        return cls(api_key=api_key, model=model, timeout=timeout)

    async def chat(
        self,
        messages: list[dict[str, str]],
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str | None:
        if not self.enabled:
            return None
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "temperature": 0.0 if json_mode else 0.2,
            "thinking": {"type": "disabled"},
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        try:
            timeout = httpx.Timeout(self.timeout, connect=min(5.0, self.timeout))
            client_options: dict[str, Any] = {"timeout": timeout}
            if self._transport is not None:
                client_options["transport"] = self._transport
            async with httpx.AsyncClient(**client_options) as client:
                response = await client.post(
                    DEEPSEEK_API_URL,
                    json=payload,
                    headers=headers,
                )
                response.raise_for_status()
                data = response.json()
            choices = data.get("choices") if isinstance(data, dict) else None
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                message = choices[0].get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str):
                    stripped = content.strip()
                    return stripped or None
            return None
        except Exception as exc:  # 官方 API 不可用时静默回退离线规则；不记录请求头或密钥。
            logger.warning(
                "DeepSeek 官方 API 调用失败，已回退离线规则：%s", type(exc).__name__
            )
            return None



INTENTS = {
    "maximum": ("最高", "最大", "峰值"),
    "minimum": ("最低", "最小"),
    "average": ("平均", "均值"),
    "abnormal": ("异常", "超限"),
    "missing": ("缺测", "缺失"),
    "summary": ("概况", "概览", "统计", "多少", "总结"),
}


def facts(data: Snapshot) -> dict[str, str]:
    valid = {p.id: p.value for p in data.points if p.value is not None}
    flagged = [p.id for p in data.points if p.abnormal]
    unknown = sum(p.abnormal is None for p in data.points)
    missing = [p.id for p in data.points if p.value is None]

    def labels(ids):
        return "、".join(ids[:20]) + ("等" if len(ids) > 20 else "")

    result = {
        "summary": f"共 {len(data.points)} 个点，有效 {len(valid)} 个，缺测 {len(missing)} 个。",
        "missing": f"缺测 {len(missing)} 个。{labels(missing)}",
        "abnormal": f"标记异常 {len(flagged)} 个，未判定 {unknown} 个。{labels(flagged)}",
    }
    if valid:
        for key, fn, title in [("maximum", max, "最大值"), ("minimum", min, "最小值")]:
            value = fn(valid.values())
            ids = [k for k, v in valid.items() if v == value]
            result[key] = f"{title} {value:g} {data.unit}（{labels(ids)}，共 {len(ids)} 个点）。"
        mean = sum(v / len(valid) for v in valid.values())
        result["average"] = f"平均值 {mean:g} {data.unit}。"
    return result


async def answer(data: Snapshot, text: str, client: DeepSeekClient, use_ai: bool):
    for point in data.points:
        if text == point.id:
            value = "缺测" if point.value is None else f"{point.value:g} {data.unit}"
            return f"{point.id} · {value}", "本地查询"
    intent = next((k for k, words in INTENTS.items() if any(w in text for w in words)), None)
    mode = "本地规则"
    if use_ai and client.enabled:
        raw = await client.chat([
            {"role": "system", "content": '只分类，输出 JSON {"intent":"..."}，可选 '
             + ", ".join(INTENTS) + " 或 unknown。"},
            {"role": "user", "content": text},
        ], json_mode=True, max_tokens=60)
        try:
            candidate = json.loads(raw or "{}").get("intent")
            if isinstance(candidate, str) and candidate in INTENTS:
                intent, mode = candidate, "DeepSeek 识别 · 本地计算"
        except (ValueError, AttributeError):
            pass
    if intent is None:
        return "可查询概况、最大值、最小值、平均值、异常、缺测，或直接输入点号。", mode
    return facts(data).get(intent, "没有有效观测值。"), mode
