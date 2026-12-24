import re

import ollama

from config import get_ollama_base_url

_selected_model: str | None = None


class LLMError(RuntimeError):
    """Raised when no text could be generated."""


class EmptyReplyError(LLMError):
    """Raised when the model replied without any text. Asking again can help."""


def _client() -> ollama.Client:
    return ollama.Client(host=get_ollama_base_url())


def _describe_error(err: Exception) -> str:
    """
    Turns an exception from the Ollama client into a message the user can act on.

    Args:
        err (Exception): The original exception

    Returns:
        message (str): The message
    """
    url = get_ollama_base_url()

    if isinstance(err, ollama.ResponseError):
        return f"Ollama at {url} returned an error: {err}"
    if isinstance(err, ConnectionError):
        return (
            f"Could not connect to Ollama at {url}. Start it with 'ollama serve' "
            "and check ollama_base_url in config.json."
        )
    return (
        f"Request to Ollama at {url} failed ({type(err).__name__}: {err}). "
        "Check ollama_base_url in config.json."
    )


def _strip_thinking(text: str) -> str:
    """
    Removes the reasoning that some models write in front of their answer.

    Args:
        text (str): The raw model output

    Returns:
        answer (str): The output without <think> blocks
    """
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Some chat templates already open the block in the prompt, so only its end shows up
    text = re.sub(r"^.*</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Never closed: the model ran out of tokens while still thinking
    text = re.sub(r"<think>.*$", "", text, flags=re.DOTALL | re.IGNORECASE)
    return text.strip()


def list_models() -> list[str]:
    """
    Lists all models available on the local Ollama server.

    Returns:
        models (list[str]): Sorted list of model names.

    Raises:
        LLMError: If the Ollama server cannot be used.
    """
    try:
        response = _client().list()
    except Exception as err:
        raise LLMError(_describe_error(err)) from err

    return sorted(m.model for m in response.models if m.model)


def select_model(model: str) -> None:
    """
    Sets the model to use for all subsequent generate_text calls.

    Args:
        model (str): An Ollama model name (must be already pulled).
    """
    global _selected_model
    _selected_model = model


def get_active_model() -> str | None:
    """
    Returns the currently selected model, or None if none has been selected.
    """
    return _selected_model


def generate_text(prompt: str, model_name: str | None = None) -> str:
    """
    Generates text using the local Ollama server.

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override

    Returns:
        response (str): Generated text, never empty

    Raises:
        LLMError: If no model is selected or the request fails
        EmptyReplyError: If the reply is empty
    """
    model = model_name or _selected_model
    if not model:
        raise LLMError(
            "No Ollama model selected. Call select_model() first or pass model_name."
        )

    try:
        response = _client().chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as err:
        if (
            isinstance(err, ollama.ResponseError)
            and err.status_code == 404
            and "model" in str(err.error).lower()
        ):
            raise LLMError(
                f"Ollama model '{model}' is not installed. "
                f"Get it with 'ollama pull {model}' or choose another model."
            ) from err
        raise LLMError(_describe_error(err)) from err

    text = _strip_thinking(response["message"]["content"] or "")
    if not text:
        raise EmptyReplyError(
            f"Ollama model '{model}' returned an empty reply. "
            "Try again or choose another model."
        )

    return text
