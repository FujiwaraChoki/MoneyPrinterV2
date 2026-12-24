import json
import re

import jsonschema
import ollama

import chatgpt

from api_client import ApiError, get_json, send_request
from config import (
    OPENAI_BASE_URL,
    get_custom_llm_api_key,
    get_custom_llm_base_url,
    get_groq_api_key,
    get_included_services,
    get_llm_model,
    get_llm_provider,
    get_ollama_base_url,
    get_openai_api_key,
    get_openrouter_api_key,
    is_hosted,
)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"

PROVIDER_LABELS = {
    "ollama": "Ollama",
    "chatgpt": "ChatGPT",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "groq": "Groq",
    "custom": "The custom LLM server",
}

# Local models can take minutes for an answer
REPLY_TIMEOUT = 600

# If the operator of a hosted version pays: a limit for one reply with its reasoning, and
# only companies that do not collect what users write
INCLUDED_OPTIONS = {"max_tokens": 16000, "provider": {"data_collection": "deny"}}

# The model lists of OpenAI and Groq do not tell what a model is made for
NOT_FOR_TEXT_PATTERN = re.compile(
    r"embedding|whisper|tts|audio|image|dall-e|moderation|realtime|transcribe|gpt-live|sora"
    r"|orpheus|prompt-guard|safeguard",
    re.IGNORECASE,
)

# Ollama chooses a small context on graphics cards with little memory. A model that thinks
# for long fills it before it answers.
OLLAMA_LARGE_CONTEXT = 16384

_selected_model: str | None = None
_selected_provider: str | None = None

# Provider and model pairs that rejected a JSON schema
_without_schema_support: set[tuple[str, str]] = set()

# Ollama models that need OLLAMA_LARGE_CONTEXT
_with_large_context: set[str] = set()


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


def _get_connection(provider: str) -> tuple[str, str]:
    """
    Gets how to reach a provider with an OpenAI-compatible API.

    Args:
        provider (str): "openai", "openrouter", "groq" or "custom"

    Returns:
        connection (tuple[str, str]): The base URL and the API key
    """
    return {
        "openai": lambda: (OPENAI_BASE_URL, get_openai_api_key()),
        "openrouter": lambda: (OPENROUTER_BASE_URL, get_openrouter_api_key()),
        "groq": lambda: (GROQ_BASE_URL, get_groq_api_key()),
        "custom": lambda: (get_custom_llm_base_url(), get_custom_llm_api_key()),
    }[provider]()


def _get_connection_problem(provider: str) -> str | None:
    """
    Checks if everything is configured that is needed to reach a provider.

    Args:
        provider (str): One of LLM_PROVIDERS

    Returns:
        problem (str | None): What to do, or None if nothing is missing
    """
    if provider == "ollama":
        return None
    if provider == "chatgpt":
        return chatgpt.get_problem()

    base_url, api_key = _get_connection(provider)
    if provider == "custom":
        if not base_url:
            return (
                "llm_provider is 'custom', but custom_llm_base_url is empty. Set it in "
                "config.json, e.g. to http://127.0.0.1:1234/v1"
            )
    elif not api_key:
        return (
            f"{provider}_api_key is not configured. Set it in config.json, or set the "
            f"environment variable {provider.upper()}_API_KEY."
        )
    return None


def check_llm_provider() -> str | None:
    """
    Checks the settings of the configured provider, without sending a request.

    Returns:
        problem (str | None): What to do before texts can be generated, or None if
            everything is configured. Without a model, one has to be selected.
    """
    provider = get_llm_provider()
    problem = _get_connection_problem(provider)
    # ChatGPT recommends a model if none is selected
    if problem or provider == "chatgpt" or get_active_model():
        return problem
    return describe_missing_model()


def _get_model_key(provider: str) -> str:
    """
    Gets the name of the setting that contains the model.

    Args:
        provider (str): One of LLM_PROVIDERS

    Returns:
        key (str): The key in config.json
    """
    return "custom_llm_model" if provider == "custom" else f"{provider}_model"


def _send(provider: str, method: str, path: str, **options) -> dict:
    """
    Sends a request to an OpenAI-compatible API.

    Args:
        provider (str): "openai", "openrouter", "groq" or "custom"
        method (str): "GET" or "POST"
        path (str): The path below the base URL
        options: Passed on to send_request

    Returns:
        body (dict): The parsed response

    Raises:
        LLMError: If the provider is not configured
        ApiError: If the request fails
    """
    problem = _get_connection_problem(provider)
    if problem:
        raise LLMError(problem)

    base_url, api_key = _get_connection(provider)
    label = PROVIDER_LABELS[provider]
    response = send_request(method, f"{base_url}{path}", label, api_key, **options)
    return get_json(response, label)


def _list_ollama_models() -> list[str]:
    """
    Lists the models that are installed on the Ollama server.

    Returns:
        models (list[str]): The model names
    """
    try:
        response = _client().list()
    except Exception as err:
        raise LLMError(_describe_error(err)) from err

    return [m.model for m in response.models if m.model]


def _can_write_text(model: dict) -> bool:
    """
    Checks if a model from the list of an OpenAI-compatible API is made for texts.

    Args:
        model (dict): The entry

    Returns:
        is_usable (bool): False if it needs or returns something else
    """
    architecture = model.get("architecture")
    if isinstance(architecture, dict) and architecture.get("output_modalities"):
        # OpenRouter. The batch variants do not answer right away.
        return architecture["output_modalities"] == ["text"] and not model["id"].endswith(
            ":batch"
        )
    return not NOT_FOR_TEXT_PATTERN.search(model["id"])


def list_models() -> list[str]:
    """
    Lists the models of the configured provider that can generate texts.

    Returns:
        models (list[str]): The model names, sorted unless the provider recommends an order.

    Raises:
        LLMError: If the provider cannot be used.
    """
    provider = get_llm_provider()
    if provider == "ollama":
        return sorted(_list_ollama_models())
    if provider == "chatgpt":
        try:
            return chatgpt.list_models()
        except (chatgpt.ChatGPTError, ApiError) as err:
            raise LLMError(str(err)) from err

    try:
        # On a server, a slow service must not keep other people waiting
        timeout, max_attempts = (8, 1) if is_hosted() else (30, 2)
        body = _send(provider, "GET", "/models", timeout=timeout, max_attempts=max_attempts)
    except ApiError as err:
        raise LLMError(str(err)) from err

    models = [
        model
        for model in body.get("data") or []
        if isinstance(model, dict) and isinstance(model.get("id"), str)
    ]
    # Someone's own server only has models that they want to use
    return sorted(
        {model["id"] for model in models if provider == "custom" or _can_write_text(model)}
    )


def select_model(model: str) -> None:
    """
    Sets the model to use for all subsequent generate_text calls, instead of the
    configured one. It is forgotten when another provider gets configured.

    Args:
        model (str): A model name of the configured provider. Ollama models must be
            already pulled.
    """
    global _selected_model, _selected_provider
    _selected_provider = get_llm_provider()
    _selected_model = model


def get_active_model() -> str | None:
    """
    Returns the selected model, otherwise the configured one, or None if there is none.
    """
    if _selected_model and _selected_provider in (None, get_llm_provider()):
        return _selected_model
    return get_llm_model() or None


def find_model() -> str | None:
    """
    Gets the model to use. If none is selected and Ollama has only one, there is nothing to
    choose. ChatGPT recommends one.

    Returns:
        model (str | None): The model, None if the user has to choose one

    Raises:
        LLMError: If Ollama or ChatGPT have to be asked and do not answer
    """
    model = get_active_model()
    provider = get_llm_provider()
    if not model and provider == "chatgpt":
        try:
            return chatgpt.get_default_model()
        except (chatgpt.ChatGPTError, ApiError) as err:
            raise LLMError(str(err)) from err
    if model or provider != "ollama":
        return model

    installed = _list_ollama_models()
    return installed[0] if len(installed) == 1 else None


def describe_missing_model() -> str:
    """
    Tells the user how to choose a model.

    Returns:
        message (str): The message
    """
    return (
        f"No language model is selected. Set {_get_model_key(get_llm_provider())} in "
        "config.json or choose one on the Settings page of the dashboard."
    )


def _has_small_context(client: ollama.Client, model: str) -> bool:
    """
    Checks if Ollama could give a model more room.

    Args:
        client (ollama.Client): The client
        model (str): The model, which was just used

    Returns:
        is_small (bool): True if its context is smaller than OLLAMA_LARGE_CONTEXT
    """
    names = {model, f"{model}:latest"}
    for running in client.ps().models:
        if running.model in names:
            return 0 < (running.context_length or 0) < OLLAMA_LARGE_CONTEXT
    return False


def _generate_with_ollama(model: str, messages: list[dict], json_schema: dict | None) -> str:
    """
    Generates text using the Ollama server.

    Args:
        model (str): The model
        messages (list[dict]): The chat messages
        json_schema (dict | None): The schema that the reply has to follow

    Returns:
        text (str): The raw reply, can be empty
    """
    if json_schema:
        # Ollama only forces the format, the model does not see the schema
        messages = _add_schema_to_messages(messages, json_schema)

    def chat() -> ollama.ChatResponse:
        # Without this option, Ollama decides or the user does with OLLAMA_CONTEXT_LENGTH
        options = {"num_ctx": OLLAMA_LARGE_CONTEXT} if model in _with_large_context else None
        return client.chat(model=model, messages=messages, format=json_schema, options=options)

    try:
        client = _client()
        response = chat()
        if response.done_reason == "length" and _has_small_context(client, model):
            _with_large_context.add(model)
            response = chat()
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

    return response["message"]["content"] or ""


def _is_strict_schema(schema: object) -> bool:
    """
    Checks if a JSON schema meets the requirements of the strict mode: every object
    lists all its properties as required and forbids others.

    Args:
        schema (object): The schema, or a part of it

    Returns:
        is_strict (bool): True if the strict mode can be used
    """
    if isinstance(schema, list):
        return all(_is_strict_schema(part) for part in schema)
    if not isinstance(schema, dict):
        return True
    if schema.get("type") == "object" or isinstance(schema.get("properties"), dict):
        if schema.get("additionalProperties") is not False:
            return False
        if set(schema.get("required") or []) != set(schema.get("properties") or {}):
            return False
    return all(_is_strict_schema(part) for part in schema.values())


def _add_schema_to_messages(messages: list[dict], json_schema: dict) -> list[dict]:
    """
    Describes a JSON schema in the last message.

    Args:
        messages (list[dict]): The chat messages
        json_schema (dict): The schema

    Returns:
        messages (list[dict]): New messages
    """
    instructions = (
        "Reply only with JSON that follows this JSON schema, without any other text:\n"
        f"{json.dumps(json_schema, ensure_ascii=False)}"
    )
    last = messages[-1]
    return [*messages[:-1], {**last, "content": f"{last['content']}\n\n{instructions}"}]


def _read_reply(body: dict, label: str, model: str) -> str:
    """
    Gets the text from a chat completion.

    Args:
        body (dict): The parsed response
        label (str): The name of the provider
        model (str): The model

    Returns:
        text (str): The raw reply, can be empty

    Raises:
        LLMError: If the response contains an error or a refusal instead
    """
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else {}
    # OpenRouter also reports errors of the model with the status code 200
    error = body.get("error") or choice.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else error
        raise LLMError(f"{label}: {' '.join(str(message).split())[:300]}")
    if not choice:
        raise LLMError(f"{label} returned an invalid response. Check its URL in config.json.")

    message = choice.get("message") or {}
    if message.get("refusal"):
        raise LLMError(f"{label} model '{model}' refused to answer: {message['refusal']}")

    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        )
    if not content and choice.get("finish_reason") == "content_filter":
        raise LLMError(f"{label}: the content filter blocked the reply of '{model}'")
    return str(content)


def _generate_with_api(
    provider: str, model: str, messages: list[dict], json_schema: dict | None
) -> str:
    """
    Generates text using an OpenAI-compatible API.

    Args:
        provider (str): "openai", "openrouter", "groq" or "custom"
        model (str): The model
        messages (list[dict]): The chat messages
        json_schema (dict | None): The schema that the reply has to follow. Models that
            do not support schemas get it as part of the prompt.

    Returns:
        text (str): The raw reply, can be empty
    """
    payload = {"model": model, "messages": messages}
    if get_included_services():
        payload |= INCLUDED_OPTIONS

    if json_schema and (provider, model) not in _without_schema_support:
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "reply",
                "strict": _is_strict_schema(json_schema),
                "schema": json_schema,
            },
        }
        try:
            body = _send(
                provider,
                "POST",
                "/chat/completions",
                payload={**payload, "response_format": response_format},
                timeout=REPLY_TIMEOUT,
            )
            return _read_reply(body, PROVIDER_LABELS[provider], model)
        except ApiError as err:
            is_about_schema = err.status in (400, 404, 422) and re.search(
                r"response_format|schema|structured|json|requested parameters",
                f"{err} {err.code}",
                re.IGNORECASE,
            )
            if not is_about_schema:
                raise LLMError(str(err)) from err
            # Groq: the model supports schemas, but this reply did not follow it
            if err.code != "json_validate_failed":
                _without_schema_support.add((provider, model))

    if json_schema:
        payload["messages"] = _add_schema_to_messages(messages, json_schema)

    try:
        body = _send(
            provider, "POST", "/chat/completions", payload=payload, timeout=REPLY_TIMEOUT
        )
    except ApiError as err:
        raise LLMError(str(err)) from err
    return _read_reply(body, PROVIDER_LABELS[provider], model)


def _generate_with_chatgpt(
    model: str, prompt: str, system: str | None, json_schema: dict | None
) -> str:
    """
    Generates text using the ChatGPT plan of the user.

    Args:
        model (str): The model
        prompt (str): User prompt
        system (str | None): Optional instructions that apply to the whole reply
        json_schema (dict | None): The schema that the reply has to follow. Models that
            do not support it get it as part of the prompt.

    Returns:
        text (str): The raw reply, can be empty
    """
    try:
        if json_schema and ("chatgpt", model) not in _without_schema_support:
            try:
                return chatgpt.generate(
                    model, prompt, system, json_schema, _is_strict_schema(json_schema)
                )
            except chatgpt.ChatGPTError as err:
                if err.status != 400 or not re.search(
                    r"text\.format|schema|structured|json", str(err), re.IGNORECASE
                ):
                    raise
                _without_schema_support.add(("chatgpt", model))
        if json_schema:
            message = {"role": "user", "content": prompt}
            prompt = _add_schema_to_messages([message], json_schema)[0]["content"]
        return chatgpt.generate(model, prompt, system)
    except (chatgpt.ChatGPTError, ApiError) as err:
        raise LLMError(str(err)) from err


def generate_text(
    prompt: str,
    model_name: str | None = None,
    system: str | None = None,
    json_schema: dict | None = None,
) -> str:
    """
    Generates text using the configured provider.

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override
        system (str | None): Optional instructions that apply to the whole reply
        json_schema (dict | None): Ask for JSON that follows this schema. Not every
            model does, use generate_json to get a validated value.

    Returns:
        response (str): Generated text, never empty

    Raises:
        LLMError: If no model can be used or the request fails
        EmptyReplyError: If the reply is empty
    """
    provider = get_llm_provider()
    model = model_name or find_model()
    if not model:
        raise LLMError(describe_missing_model())

    messages = [{"role": "user", "content": prompt}]
    if system:
        messages.insert(0, {"role": "system", "content": system})

    if provider == "ollama":
        reply = _generate_with_ollama(model, messages, json_schema)
    elif provider == "chatgpt":
        reply = _generate_with_chatgpt(model, prompt, system, json_schema)
    else:
        reply = _generate_with_api(provider, model, messages, json_schema)

    text = _strip_thinking(reply)
    if not text:
        raise EmptyReplyError(
            f"{PROVIDER_LABELS[provider]} model '{model}' returned an empty reply. "
            "Try again or choose another model."
        )

    return text


def _parse_json(text: str) -> object:
    """
    Finds the JSON value in a reply. Models like to add a sentence or a code block.

    Args:
        text (str): The reply

    Returns:
        value (object): The parsed value

    Raises:
        ValueError: If there is none
    """
    try:
        return json.loads(text)
    except ValueError as err:
        problem = err

    # The longest value, the text around it can contain brackets as well
    decoder = json.JSONDecoder()
    longest, position = None, 0
    while match := re.compile(r"[{\[]").search(text, position):
        try:
            value, end = decoder.raw_decode(text, match.start())
        except ValueError:
            position = match.end()
            continue
        if longest is None or end - match.start() > longest[1]:
            longest = (value, end - match.start())
        position = end

    if longest is None:
        raise ValueError(f"the reply is not valid JSON ({problem})")
    return longest[0]


def _wrap_schema(json_schema: dict) -> dict:
    """
    Puts a schema into an object with a single property, because the APIs only accept
    objects.

    Args:
        json_schema (dict): The schema of the value

    Returns:
        schema (dict): The schema of an object with the value as "result"
    """
    inner = dict(json_schema)
    # References like "#/$defs/name" are relative to the outermost schema
    definitions = {key: inner.pop(key) for key in ("$defs", "definitions") if key in inner}
    return {
        "type": "object",
        "properties": {"result": inner},
        "required": ["result"],
        "additionalProperties": False,
        **definitions,
    }


def generate_json(
    prompt: str, json_schema: dict, system: str | None = None, attempts: int = 3
) -> object:
    """
    Generates a JSON value using the configured provider. A reply that does not follow
    the schema is requested again, together with the reason.

    Args:
        prompt (str): User prompt
        json_schema (dict): The JSON schema of the value
        system (str | None): Optional instructions that apply to the whole reply
        attempts (int): How often to ask

    Returns:
        value (object): The parsed value, it follows the schema

    Raises:
        LLMError: If the request fails or no reply follows the schema
    """
    is_wrapped = json_schema.get("type") != "object"
    schema = _wrap_schema(json_schema) if is_wrapped else json_schema
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)

    problem = ""
    for _ in range(max(1, attempts)):
        question = prompt
        if problem:
            question += (
                f"\n\nYour previous reply could not be used: {problem}. "
                "Reply only with JSON that follows the schema."
            )

        try:
            value = _parse_json(generate_text(question, system=system, json_schema=schema))
        except (EmptyReplyError, ValueError) as err:
            problem = str(err).rstrip(".")
            continue

        if is_wrapped and not (isinstance(value, dict) and "result" in value):
            # Models without schema support tend to leave the outer object away
            value = {"result": value}
        invalid = jsonschema.exceptions.best_match(validator.iter_errors(value))
        if invalid is None:
            return value["result"] if is_wrapped else value
        problem = f"{invalid.json_path}: {invalid.message[:300]}"

    raise LLMError(f"The model did not return usable JSON after {attempts} attempts: {problem}")
