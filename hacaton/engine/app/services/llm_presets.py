"""Пресеты LLM-провайдеров, включая on-prem Ollama/vLLM (требуют env allowlist)."""

from __future__ import annotations

from typing import Any


def llm_presets() -> list[dict[str, Any]]:
    return [
        {
            "id": "nanogpt",
            "title": "NanoGPT",
            "provider": "nanogpt",
            "base_url": "https://nano-gpt.com/api/v1",
            "model": "deepseek/deepseek-chat",
            "strong_model": "deepseek/deepseek-reasoner",
            "local": False,
            "requires_env_allowlist": [],
        },
        {
            "id": "openai",
            "title": "OpenAI-compatible",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "strong_model": "gpt-4o",
            "local": False,
            "requires_env_allowlist": [],
        },
        {
            "id": "openrouter",
            "title": "OpenRouter",
            "provider": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "model": "openai/gpt-4o-mini",
            "strong_model": "openai/gpt-4o",
            "local": False,
            "requires_env_allowlist": [],
        },
        {
            "id": "ollama",
            "title": "Ollama (on-prem)",
            "provider": "ollama",
            "base_url": "http://ollama:11434/v1",
            "model": "qwen2.5:7b",
            "strong_model": "qwen2.5:14b",
            "local": True,
            "requires_env_allowlist": ["ollama:11434"],
            "hint": "Добавьте ollama:11434 в LLM_ALLOWED_LOCAL_ENDPOINTS",
        },
        {
            "id": "vllm",
            "title": "vLLM (on-prem)",
            "provider": "vllm",
            "base_url": "http://vllm:8000/v1",
            "model": "Qwen/Qwen2.5-7B-Instruct",
            "strong_model": "Qwen/Qwen2.5-14B-Instruct",
            "local": True,
            "requires_env_allowlist": ["vllm:8000"],
            "hint": "Добавьте vllm:8000 в LLM_ALLOWED_LOCAL_ENDPOINTS",
        },
    ]
