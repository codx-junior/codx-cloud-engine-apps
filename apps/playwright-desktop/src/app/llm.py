from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit

from .config import Settings

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
os.environ.setdefault("BROWSER_USE_SETUP_LOGGING", "false")

# DeepSeek's chat template occasionally leaks tool/thinking markup into plain
# text completions. It must not become part of a generated Python test.
_DSML_TAG_RE = re.compile(r"</?｜[^>]*>")


def resolved_provider(settings: Settings) -> tuple[str, str, str, str]:
    """Return (provider, base_url, api_key, model) for this deployment."""

    host = (urlsplit(settings.ai_base_url).hostname or "").lower()
    provider = (
        "deepseek"
        if host == "deepseek.com"
        or host.endswith(".deepseek.com")
        or settings.ai_model.strip().lower().startswith("deepseek-")
        else "openai"
    )
    return (
        provider,
        settings.ai_base_url,
        settings.ai_api_key.get_secret_value(),
        settings.ai_model,
    )


def make_browser_use_llm(settings: Settings) -> Any:
    provider, base_url, api_key, model = resolved_provider(settings)
    if provider == "deepseek":
        from .deepseek_llm import RepairingChatDeepSeek

        return RepairingChatDeepSeek(
            model=model,
            api_key=api_key,
            base_url=base_url,
            max_tokens=settings.ai_max_tokens,
            timeout=settings.agent_llm_timeout_seconds,
            client_params={"max_retries": settings.agent_llm_max_retries},
        )

    from browser_use.llm.openai.chat import ChatOpenAI

    kwargs: dict[str, Any] = {
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
        "max_completion_tokens": settings.ai_max_tokens,
        "timeout": settings.agent_llm_timeout_seconds,
        "max_retries": settings.agent_llm_max_retries,
        "reasoning_effort": "low",
    }
    return ChatOpenAI(**kwargs)


async def complete_text(
    settings: Settings,
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int | None = None,
) -> str:
    """One non-streaming chat completion through the configured OpenAI-compatible API."""

    content, _usage = await chat_completion(
        settings,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=max_tokens,
        temperature=0.1,
    )
    return content


async def chat_completion(
    settings: Settings,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int | None = None,
    temperature: float = 0.1,
    json_mode: bool = False,
) -> tuple[str, dict[str, int] | None]:
    """Call the configured OpenAI-compatible chat endpoint with a message list."""

    from openai import AsyncOpenAI

    _provider, base_url, api_key, model = resolved_provider(settings)
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=settings.test_generation_timeout_seconds,
        max_retries=settings.agent_llm_max_retries,
    )
    try:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or settings.test_llm_max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        response = await client.chat.completions.create(
            **kwargs
        )
    finally:
        await client.close()
    if not response.choices:
        raise RuntimeError("The model endpoint returned no completion choices.")
    usage = None
    if response.usage is not None:
        usage = {
            "prompt_tokens": int(getattr(response.usage, "prompt_tokens", 0) or 0),
            "completion_tokens": int(getattr(response.usage, "completion_tokens", 0) or 0),
            "total_tokens": int(getattr(response.usage, "total_tokens", 0) or 0),
        }
    return response.choices[0].message.content or "", usage


def extract_python_code(text: str) -> str:
    """Extract a Python test file from a model response."""

    text = _DSML_TAG_RE.sub("", text)
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    candidates = [block.strip() for block in blocks] or [text.strip()]
    for candidate in candidates:
        if "def test_" in candidate:
            return candidate + ("\n" if not candidate.endswith("\n") else "")
    if candidates:
        return candidates[0] + ("\n" if not candidates[0].endswith("\n") else "")
    return ""
