"""Bounded DeepSeek JSON transport. Credentials never enter returned receipts."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelServiceError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ModelServiceError("Model endpoint redirect refused.")


@dataclass(frozen=True)
class DeepSeekConfig:
    api_key: str = field(repr=False)
    model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com"
    max_output_tokens: int = 512
    max_body_bytes: int = 12000
    timeout_s: float = 30
    input_usd_per_million: float = 0.30
    output_usd_per_million: float = 1.20
    allow_local_test: bool = False

    def __post_init__(self):
        url = urlsplit(self.base_url)
        official = url.scheme == "https" and url.hostname == "api.deepseek.com" and url.port in {None, 443}
        local = self.allow_local_test and url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost"}
        if not (official or local) or url.username or url.password or url.query or url.fragment:
            raise ValueError("Only the official HTTPS endpoint or an explicit local test endpoint is allowed.")
        if url.path.rstrip("/") not in {"", "/v1"} or not self.api_key.strip():
            raise ValueError("Invalid model endpoint or empty credential.")
        if not 1 <= self.max_output_tokens <= 512 or not 1 <= self.max_body_bytes <= 12000:
            raise ValueError("Model request/output limits exceeded.")
        if not 0 < self.timeout_s <= 60:
            raise ValueError("Model timeout must be within 60 seconds.")
        if self.input_usd_per_million <= 0 or self.output_usd_per_million <= 0:
            raise ValueError("Prices must be positive.")

    @classmethod
    def load(cls, project_dir: Path):
        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            path = Path(project_dir) / ".run" / "secrets" / "deepseek.key"
            if path.is_file():
                key = path.read_text(encoding="utf-8-sig").strip()
        if not key:
            raise ValueError("Set DEEPSEEK_API_KEY or the ignored local DeepSeek key file.")
        return cls(api_key=key, model=os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"),
                   base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))

    def public(self):
        return {name: getattr(self, name) for name in (
            "model", "base_url", "max_output_tokens", "max_body_bytes",
            "timeout_s", "input_usd_per_million", "output_usd_per_million",
        )}


class DeepSeekClient:
    def __init__(self, config: DeepSeekConfig):
        self.config = config
        self.opener = build_opener(NoRedirect())

    def redact(self, value):
        if isinstance(value, str):
            return re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[REDACTED]",
                          value.replace(self.config.api_key, "[REDACTED]"))
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {key: self.redact(item) for key, item in value.items()
                    if key not in {"reasoning_content", "authorization", "api_key"}}
        return value

    def body(self, messages):
        payload = {"model": self.config.model, "messages": messages,
                   "max_tokens": self.config.max_output_tokens,
                   "thinking": {"type": "disabled"},
                   "response_format": {"type": "json_object"}, "stream": False}
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(raw) > self.config.max_body_bytes:
            raise ModelServiceError("Model context exceeds the configured byte limit.")
        return raw

    def reserve_micro_usd(self, body):
        # Conservative text-only local estimate; provider usage is the billing authority.
        import math
        return math.ceil(
            (len(body) + 2048) * self.config.input_usd_per_million
            + self.config.max_output_tokens * self.config.output_usd_per_million
        )

    def complete(self, messages):
        body = self.body(messages)
        request = Request(self.config.base_url.rstrip("/") + "/chat/completions", data=body,
                          headers={"Authorization": "Bearer " + self.config.api_key,
                                   "Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=self.config.timeout_s) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ModelServiceError("Model response exceeds the configured limit.")
                data = json.loads(raw)
        except HTTPError as exc:
            # Never log response bodies or request headers.
            exc.close()
            raise ModelServiceError(f"DeepSeek returned HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise ModelServiceError("DeepSeek connection failed or timed out; usage is uncertain.") from None
        except (ValueError, KeyError, TypeError):
            raise ModelServiceError("DeepSeek returned an invalid response envelope.") from None
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
            receipt = {"id": data.get("id"), "model": data.get("model", self.config.model),
                       "finish_reason": choice.get("finish_reason"),
                       "content": content if isinstance(content, str) else "",
                       "usage": data.get("usage") if isinstance(data.get("usage"), dict) else None}
            return self.redact(receipt)
        except (KeyError, TypeError, IndexError):
            raise ModelServiceError("DeepSeek returned an invalid completion envelope.") from None
