"""Creates the Gemini chat models through LangChain."""
from __future__ import annotations

from backend import config


class LLMNotConfiguredError(RuntimeError):
    pass


def _gemini(model: str):
    # Imported here so the rest of the app (and the tests) work without the package loaded.
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=config.GOOGLE_API_KEY,
        temperature=config.LLM_TEMPERATURE,
        max_retries=config.LLM_ATTEMPTS_PER_MODEL,  # google-genai: total attempts per call
        timeout=config.LLM_TIMEOUT_SECONDS,
    )


def create_gemini_llm():
    """Return a LangChain ChatGoogleGenerativeAI model, or raise if no API key is set."""
    if not config.llm_configured():
        raise LLMNotConfiguredError(
            "GOOGLE_API_KEY is not set. Create a key at https://aistudio.google.com/app/apikey, "
            "copy .env.example to .env, put the key in GOOGLE_API_KEY and restart the backend."
        )
    return _gemini(config.GEMINI_MODEL)


def create_fallback_llms() -> list:
    """Backup models used (via LangChain's with_fallbacks) when the main model errors,
    e.g. Google returns 503 'model experiencing high demand'."""
    if not config.llm_configured():
        return []
    return [_gemini(m) for m in config.GEMINI_FALLBACK_MODELS if m != config.GEMINI_MODEL]
