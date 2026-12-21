"""对接 Chat Completions 兼容服务，隔离网络和协议错误。"""
import json
import os
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from http.client import HTTPException


class Model(Protocol):
    def ask(self, system: str, payload: dict) -> dict: ...


class ModelError(Exception):
    pass


class InvalidOutput(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ChatModel:
    def __init__(self, base: str, name: str, key: str, timeout=40):
        url = urlsplit(base)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        if (not name or not url.hostname or url.username is not None or url.query or url.fragment
                or not (url.scheme == "https" or (local and url.scheme == "http"))):
            raise ValueError("请配置 KAG_MODEL 和有效的 KAG_BASE_URL，远程地址需要 HTTPS。")
        if not local and not key:
            raise ValueError("远程模型需要设置 KAG_API_KEY。")
        self.endpoint = base.rstrip("/") + "/chat/completions"
        self.local = local
        self.name, self._key, self.timeout = name, key, timeout

    @classmethod
    def from_env(cls):
        return cls(*(os.getenv("KAG_" + k, "").strip() for k in ("BASE_URL", "MODEL", "API_KEY")))

    def ask(self, system: str, payload: dict) -> dict:
        body = {"model": self.name, "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}
        ], "stream": False}
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        try:
            request = Request(self.endpoint, data=json.dumps(body).encode(), headers=headers)
            opener = build_opener(NoRedirect, ProxyHandler({})) if self.local else build_opener(NoRedirect)
            with opener.open(request, timeout=self.timeout) as reply:
                raw = reply.read(512_001)
        except HTTPError as exc:
            exc.close()
            raise ModelError(f"模型服务返回 HTTP {exc.code}，请检查接入配置及额度。") from None
        except (OSError, URLError, HTTPException, ValueError):
            raise ModelError("模型连接失败，请检查地址、网络和超时设置。") from None
        try:
            if len(raw) > 512_000:
                raise InvalidOutput
            choice = json.loads(raw)["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise InvalidOutput
            content = choice["message"]["content"].strip()
            if content.startswith("```json") and content.endswith("```"):
                content = content[7:-3]
            result = json.loads(content)
            if not isinstance(result, dict):
                raise InvalidOutput
            return result
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
            raise InvalidOutput from None
