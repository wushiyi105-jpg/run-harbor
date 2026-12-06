"""OpenAI-compatible chat completions adapter (stdlib HTTP)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlparse


class ModelError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelError(f"模型地址返回 HTTP {code} 重定向，已拒绝发送")


class OpenAIChatClient:
    def __init__(self, base_url: str, model: str, api_key: str, timeout: int = 30):
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("API 地址必须是 http(s) URL")
        self.base_url = base_url.rstrip("/")
        self.model = model.strip()
        self.api_key = api_key
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect)
        if not self.model:
            raise ValueError("模型名称不能为空")

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def chat(self, messages, timeout=None):
        body = json.dumps(
            {
                "model": self.model,
                "messages": messages,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as response:
                raw = response.read(1_500_000)
        except urllib.error.HTTPError as exc:
            detail = exc.read(400).decode("utf-8", "replace")
            raise ModelError(f"模型返回 HTTP {exc.code}：{detail[:300]}") from None
        except ModelError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelError(f"模型连接失败：{exc}") from None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ModelError("模型返回的不是 JSON") from None
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ModelError("模型响应缺少 choices[0].message.content") from None
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise ModelError("模型返回了空内容")
        return {"content": content, "usage": payload.get("usage"), "provider": self.base_url, "model": self.model}
