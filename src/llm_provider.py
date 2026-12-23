import requests

from config import (
    get_gemini_api_base_url,
    get_gemini_api_key,
    get_gemini_api_mode,
    get_gemini_text_model,
    get_llm_provider,
    get_ollama_base_url,
)

_selected_model: str | None = None


def _client():
    import ollama

    return ollama.Client(host=get_ollama_base_url())


def list_models() -> list[str]:
    """
    Lists all models available on the configured LLM provider.

    Returns:
        models (list[str]): Sorted list of model names.
    """
    if get_llm_provider() == "gemini":
        return [get_gemini_text_model()]

    response = _client().list()
    return sorted(m.model for m in response.models)


def select_model(model: str) -> None:
    """
    Sets the model to use for all subsequent generate_text calls.

    Args:
        model (str): Model name for the active provider.
    """
    global _selected_model
    _selected_model = model


def get_active_model() -> str | None:
    """
    Returns the currently selected model, or None if none has been selected.
    """
    if _selected_model:
        return _selected_model
    if get_llm_provider() == "gemini":
        return get_gemini_text_model()
    return None


def _extract_interactions_text(body: dict) -> str:
    status = body.get("status")
    if status and status != "completed":
        raise RuntimeError(
            f"Gemini Interactions API did not complete (status='{status}')."
        )

    texts: list[str] = []
    for step in body.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []):
            if item.get("type") == "text" and item.get("text"):
                texts.append(str(item["text"]))

    return "\n".join(texts).strip()


def _extract_generate_content_text(body: dict) -> str:
    texts: list[str] = []
    for candidate in body.get("candidates", []):
        content = candidate.get("content", {})
        for part in content.get("parts", []):
            text = part.get("text")
            if text:
                texts.append(str(text))

    return "\n".join(texts).strip()


DEFAULT_GEMINI_FALLBACK_MODELS = (
    "gemini-helium",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
)


def _call_gemini_once(
    base_url: str,
    model: str,
    mode: str,
    prompt: str,
    headers: dict,
) -> requests.Response:
    if mode == "interactions":
        endpoint = f"{base_url}/interactions"
        payload = {
            "model": model,
            "input": prompt,
            "store": False,
        }
    else:
        endpoint = f"{base_url}/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
        }
    return requests.post(endpoint, headers=headers, json=payload, timeout=120)


def generate_text_gemini(prompt: str, model_name: str = None) -> str:
    """
    Generates text using the Gemini REST API.

    Supports both the Interactions API (``POST /v1beta/interactions``, default)
    and legacy ``generateContent`` (``POST /v1beta/models/{model}:generateContent``).
    Falls back to alternate Gemini models on temporary HTTP 503/429 responses.

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override

    Returns:
        response (str): Generated text
    """
    api_key = get_gemini_api_key()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured. Set gemini_api_key in config.json "
            "or export the GEMINI_API_KEY environment variable."
        )

    base_url = get_gemini_api_base_url().rstrip("/")
    primary_model = model_name or _selected_model or get_gemini_text_model()
    mode = get_gemini_api_mode()
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}

    candidates = [primary_model]
    for fallback in DEFAULT_GEMINI_FALLBACK_MODELS:
        if fallback not in candidates:
            candidates.append(fallback)

    response = None
    used_model = primary_model
    for idx, model in enumerate(candidates):
        used_model = model
        response = _call_gemini_once(base_url, model, mode, prompt, headers)
        if response.status_code in (429, 503) and idx < len(candidates) - 1:
            continue
        break

    response.raise_for_status()
    body = response.json()
    combined = (
        _extract_interactions_text(body)
        if mode == "interactions"
        else _extract_generate_content_text(body)
    )

    if not combined:
        raise RuntimeError(
            f"Gemini API returned no text content for model '{used_model}' (mode='{mode}')."
        )
    return combined


def generate_text(prompt: str, model_name: str = None) -> str:
    """
    Generates text using the configured LLM provider ('gemini' or 'ollama').

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override

    Returns:
        response (str): Generated text
    """
    provider = get_llm_provider()
    if provider == "gemini":
        return generate_text_gemini(prompt, model_name=model_name)

    model = model_name or _selected_model
    if not model:
        raise RuntimeError(
            "No Ollama model selected. Call select_model() first or pass model_name."
        )

    response = _client().chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
    )

    return response["message"]["content"].strip()
