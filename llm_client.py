"""OpenAI-compatible Chat Completions client using Python standard library only."""

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


class ConfigError(RuntimeError):
    """Raised when required LLM environment variables are missing or invalid."""


class LLMError(RuntimeError):
    """Raised when an LLM API call fails."""


@dataclass
class LLMConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    thinking: str = ""
    timeout: int = 60


@dataclass
class ChatResult:
    content: str
    returned_model: str


PLACEHOLDER_KEYS = {
    "",
    "your_api_key_here",
    "your_redteam_api_key_here",
    "sk-xxx",
    "replace_me",
}


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars.

    Checks ``key not in os.environ`` so explicitly setting ``LLM_THINKING=``
    on the command line clears the value from ``.env`` instead of being overwritten.
    """
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lstrip("\ufeff")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(env_path: Optional[Path] = None) -> LLMConfig:
    """Read and validate LLM_BASE_URL, LLM_MODEL, and LLM_API_KEY."""
    if env_path is not None:
        load_dotenv(env_path)

    base_url = os.environ.get("LLM_BASE_URL", "").strip()
    model = os.environ.get("LLM_MODEL", "").strip()
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    thinking = os.environ.get("LLM_THINKING", "").strip().lower()
    timeout_raw = os.environ.get("LLM_TIMEOUT", "60").strip()

    missing: List[str] = []
    if not base_url:
        missing.append("LLM_BASE_URL")
    if not model:
        missing.append("LLM_MODEL")
    if not api_key or api_key in PLACEHOLDER_KEYS:
        missing.append("LLM_API_KEY")

    if missing:
        raise ConfigError(
            "缺少必需的环境变量：" + ", ".join(missing) + "\n"
            "请先配置环境变量，或在项目目录下复制 .env.example 为 .env 并填写真实密钥：\n"
            "  export LLM_BASE_URL=https://api.deepseek.com\n"
            "  export LLM_MODEL=deepseek-flash\n"
            "  export LLM_API_KEY=<你的密钥>\n"
            "程序不会自动回退到其他模型服务。"
        )

    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ConfigError(f"LLM_BASE_URL 必须以 http:// 或 https:// 开头，当前值：{base_url}")

    try:
        timeout = max(5, int(timeout_raw))
    except ValueError:
        timeout = 60

    return LLMConfig(
        base_url=base_url,
        model=model,
        api_key=api_key,
        thinking=thinking,
        timeout=timeout,
    )


def build_completions_endpoint(base_url: str) -> str:
    """Join /chat/completions safely without duplicating it if already present."""
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    return clean + "/chat/completions"


class OpenAICompatibleClient:
    """Minimal Chat Completions client compatible with DeepSeek, OpenAI, and Ollama."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.endpoint = build_completions_endpoint(config.base_url)

    def _redact(self, text: str) -> str:
        if self.config.api_key and self.config.api_key in text:
            return text.replace(self.config.api_key, "[REDACTED]")
        return text

    def chat_completion(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.4,
        response_format: Optional[Dict[str, str]] = None,
    ) -> ChatResult:
        payload: Dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if self.config.thinking in ("enabled", "disabled"):
            payload["thinking"] = {"type": self.config.thinking}

        for _ in range(3):
            try:
                data = self._post_json(payload)
                break
            except LLMError as exc:
                err_msg = str(exc).lower()
                # Compatibility fallback when switching from DeepSeek to another provider
                if "thinking" in payload and "thinking" in err_msg:
                    payload.pop("thinking", None)
                    continue
                if "response_format" in payload and "response_format" in err_msg:
                    payload.pop("response_format", None)
                    continue
                raise
        else:
            data = self._post_json(payload)

        choices = data.get("choices") or []
        if not choices:
            raise LLMError("模型接口返回结果中缺少 choices 字段")

        message = choices[0].get("message") or {}
        content = (message.get("content") or "").strip()
        if not content:
            raise LLMError("模型接口返回了空内容")

        returned_model = str(data.get("model") or self.config.model).strip()
        return ChatResult(content=content, returned_model=returned_model)

    def _post_json(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
                "User-Agent": "xianwen-zaizuo/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            finally:
                exc.close()
            detail = self._redact(detail)
            if len(detail) > 400:
                detail = detail[:400] + "..."
            raise LLMError(f"模型接口请求失败（HTTP {exc.code}）：{detail}") from None
        except urllib.error.URLError as exc:
            reason = self._redact(str(exc.reason))
            raise LLMError(f"无法连接模型接口：{reason}") from None
        except (TimeoutError, socket.timeout):
            raise LLMError(f"模型接口请求超时（>{self.config.timeout}s）") from None

        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LLMError(f"模型接口返回的不是合法 JSON：{exc}") from None
