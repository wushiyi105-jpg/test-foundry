from __future__ import annotations

import json
from urllib.parse import urlparse

import httpx


class ModelError(RuntimeError):
    def __init__(self, message: str, *, category: str = "model_error") -> None:
        super().__init__(message)
        self.category = category


class OpenAICompatibleClient:
    def __init__(self, *, base_url: str, model: str, api_key: str, timeout: float = 40.0) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ModelError("API Base URL 必须是 http(s) 地址", category="config")
        if parsed.username or parsed.password:
            raise ModelError("API Base URL 不能包含账号密码", category="config")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def complete_json(
        self, *, messages: list[dict[str, str]], schema_name: str
    ) -> dict[str, object]:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "metadata": {"schema": schema_name},
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
                response = client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ModelError("模型请求超时，已保留输入和草稿", category="timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError("无法连接模型服务，请检查 Base URL 与网络", category="network") from exc
        if 300 <= response.status_code < 400:
            raise ModelError("模型服务返回重定向；为避免泄露 Key，未跟随", category="redirect")
        if response.status_code in {401, 403}:
            raise ModelError("模型鉴权失败，请检查 API Key", category="auth")
        if response.status_code == 429:
            raise ModelError("模型服务限流，请稍后重试", category="rate_limit")
        if response.status_code >= 400:
            raise ModelError(f"模型服务返回 HTTP {response.status_code}", category="http")
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            parsed = _json_content(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError("模型响应不是约定的 JSON 结构", category="schema") from exc
        if not isinstance(parsed, dict):
            raise ModelError("模型响应必须是 JSON 对象", category="schema")
        return parsed

    def test_connection(self) -> str:
        result = self.complete_json(
            messages=[
                {"role": "system", "content": "Return only a JSON object."},
                {"role": "user", "content": 'Return {"ok": true}.'},
            ],
            schema_name="connection_test",
        )
        if result.get("ok") is not True:
            raise ModelError("连接成功但返回结构不符合测试约定", category="schema")
        return "连接成功，已验证鉴权与 JSON 返回。"


def _json_content(content: object) -> object:
    if not isinstance(content, str):
        raise ValueError("content is not text")
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].startswith("```") and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
    return json.loads(text)
