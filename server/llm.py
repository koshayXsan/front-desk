"""The only file that talks to AI models. LLM_PROVIDER picks Gemini or Ollama."""
import json
import logging
import time
from functools import lru_cache

import httpx
from google import genai
from google.genai import errors, types

from server import config

# Google's library moved from httpx to httpx2. Their errors look the same but aren't related, so
# catching only one of them lets the other crash the app.
try:
    import httpx2
    NETWORK_ERRORS = (httpx.HTTPError, httpx2.HTTPError)
except ImportError:
    NETWORK_ERRORS = (httpx.HTTPError,)


log = logging.getLogger("campus-bot")


# Replies usually take 1 to 5 seconds. After 10 the model is stuck, so move on to the backup.
# Google doesn't accept anything shorter than 10.
ANSWER_TIMEOUT_MS = 10_000


class LLMError(Exception):
    pass


class BadJSON(LLMError):
    pass


class RateLimited(LLMError):
    """Too many requests this minute."""


class DailyLimit(RateLimited):
    """Out of free requests until midnight Pacific time."""


@lru_cache
def gemini():
    if not config.GEMINI_API_KEY:
        raise LLMError("GEMINI_API_KEY is not set")
    return genai.Client(api_key=config.GEMINI_API_KEY,
                        http_options=types.HttpOptions(timeout=20_000))


def _gemini_call(func, model, backup=None, **kwargs):
    """Gemini sometimes fails for a moment, so try up to 3 times before giving up.

    With a backup model, the second try goes to that one. Being busy or over a limit is
    usually about one model, not all of them.
    """
    start = time.monotonic()
    for wait in (0.5, 1.5, None):
        use = backup if backup and wait == 1.5 else model
        try:
            return func(model=use, **kwargs)
        except errors.APIError as e:
            if e.code == 429:
                error = DailyLimit("Gemini daily limit reached") if "PerDay" in str(e) else \
                    RateLimited("Gemini limit reached")
            else:
                error = LLMError(f"Gemini error {e.code}")
            # 5xx is a problem on Google's side. Anything else will fail the same way again,
            # unless there's another model to try.
            can_retry = e.code >= 500 or bool(backup)
        except NETWORK_ERRORS as e:
            error, can_retry = LLMError(f"could not reach Gemini ({type(e).__name__})"), True
        log.warning("%s: %s", use, error)
        # Vercel stops the whole request at 60 seconds, and nobody waits that long anyway.
        if not can_retry or wait is None or time.monotonic() - start > 15:
            raise error
        time.sleep(wait)


def _ollama_call(path, body):
    try:
        r = httpx.post(config.OLLAMA_HOST + path, json=body, timeout=120)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:
        raise LLMError(f"Ollama error: {e}") from e


def embed_documents(items):
    """items is a list of (title, text). Returns one vector per item."""
    if config.LLM_PROVIDER == "gemini":
        return _gemini_embed([f"title: {title} | text: {text}" for title, text in items])
    return _ollama_embed([f"search_document: {text}" for _, text in items])


def embed_query(question):
    if config.LLM_PROVIDER == "gemini":
        return _gemini_embed([f"task: search result | query: {question}"])[0]
    return _ollama_embed([f"search_query: {question}"])[0]


def _gemini_embed(texts, batch=50):
    vectors = []
    for i in range(0, len(texts), batch):
        # each text needs its own Content, or Gemini returns one vector for all of them
        contents = [types.Content(parts=[types.Part(text=t)]) for t in texts[i:i + batch]]
        res = _gemini_call(
            gemini().models.embed_content,
            model=config.GEMINI_EMBED_MODEL,
            contents=contents,
            config=types.EmbedContentConfig(output_dimensionality=config.EMBED_DIM),
        )
        vectors += [e.values for e in res.embeddings]
    if len(vectors) != len(texts):
        raise LLMError(f"asked for {len(texts)} embeddings, got {len(vectors)}")
    return vectors


def _ollama_embed(texts):
    return _ollama_call("/api/embed", {"model": config.OLLAMA_EMBED_MODEL, "input": texts})[
        "embeddings"]


def generate_json(system, prompt, schema):
    """Ask the model for an answer in a fixed JSON shape. Asks once more if the JSON is broken."""
    try:
        return _generate_json(system, prompt, schema)
    except BadJSON:
        return _generate_json(system, prompt, schema)


def _generate_json(system, prompt, schema):
    if config.LLM_PROVIDER == "gemini":
        res = _gemini_call(
            gemini().models.generate_content,
            model=config.GEMINI_MODEL,
            backup=config.GEMINI_BACKUP_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                http_options=types.HttpOptions(timeout=ANSWER_TIMEOUT_MS),
                system_instruction=system,
                temperature=0,
                response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
        raw = res.text
    else:
        raw = _ollama_call("/api/chat", {
            "model": config.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "format": schema,
            "stream": False,
            "options": {"temperature": 0, "num_ctx": 8192},
        })["message"]["content"]

    try:
        data = json.loads(raw or "")
    except json.JSONDecodeError as e:
        raise BadJSON("model did not return valid JSON") from e
    if not isinstance(data, dict):
        raise BadJSON("model did not return a JSON object")
    return data
