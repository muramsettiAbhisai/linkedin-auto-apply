"""Gemini client construction and the free-tier model fallback chain."""

import os

from browser_use import ChatGoogle


def build_llm(model: str | None = None) -> ChatGoogle:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set. Put it in .env")
    model = model or os.getenv("GEMINI_MODEL", "gemini-flash-latest")
    # Cap thinking: uncapped thoughts were eating the whole output budget and
    # truncating action JSON (MAX_TOKENS). API differs per family:
    #   - flash-latest (3.5) / flash-lite-latest / 2.5 -> thinking_budget (tokens)
    #   - gemini-3-flash-preview & other 3.x previews  -> thinking_level
    #   - 2.0 family                                   -> no thinking at all
    think: dict = {}
    if (model in ("gemini-flash-latest", "gemini-flash-lite-latest")
            or "2.5" in model or "3.5" in model):
        think["thinking_budget"] = 1024
    elif "2.0" not in model:
        think["thinking_level"] = "low"
    return ChatGoogle(
        model=model,
        api_key=api_key,
        temperature=0.2,
        max_output_tokens=16384,
        **think,
    )


# Free Gemini models to rotate through when quota (429) is hit, BEST-FIRST.
# Free-tier quota is PER MODEL, so each distinct family below is a separate
# 429 budget. Don't add aliases of models already here (e.g. 3.1-flash-lite
# next to flash-lite-latest) — aliases share quota with their target.
# 3.5 Flash (20 req/day) -> 3 Flash (20/day) -> 3.1 Flash Lite (500/day)
# -> 2.5 Flash -> 2.5 Flash Lite (biggest free daily quota) -> 2.0 Flash.
DEFAULT_MODEL_CHAIN = [
    "gemini-flash-latest",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]


def model_chain() -> list[str]:
    """The ordered list of models to try. GEMINI_MODEL_CHAIN overrides;
    otherwise GEMINI_MODEL (if set) leads the default chain."""
    raw = os.getenv("GEMINI_MODEL_CHAIN")
    if raw:
        return [m.strip() for m in raw.split(",") if m.strip()]
    chain = list(DEFAULT_MODEL_CHAIN)
    primary = os.getenv("GEMINI_MODEL")
    if primary:
        if primary in chain:
            chain.remove(primary)
        chain = [primary] + chain
    return chain


def is_quota_error(history) -> bool:
    """True if the agent failed because a model's free quota was exhausted."""
    try:
        for e in history.errors():
            if e and ("RESOURCE_EXHAUSTED" in e or "429" in e):
                return True
    except Exception:
        pass
    return False
