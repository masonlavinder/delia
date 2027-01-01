"""The one place that talks to an AI service.

Two providers behind one function, `ask_json`:

  * cloudflare — Workers AI over its REST API. The default when its credentials
    are present. Plain `requests`, nothing extra to install on the Pi.
  * anthropic  — Claude, via the `anthropic` package. Used when only its key is
    present, or when PANEL_AI_PROVIDER=anthropic.

Nothing a model says is trusted. Workers AI does not guarantee that a reply
matches the schema it was given, so every reply goes through the caller's
`parse`, and a reply that fails is sent back ONCE with the reason.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Callable, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

CF_MODEL = "@cf/google/gemma-4-26b-a4b-it"
CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CLAUDE_MODEL = "claude-opus-5"

EFFORT = os.environ.get("PANEL_AI_EFFORT", "low")      # Claude only
TIMEOUT_S = float(os.environ.get("PANEL_AI_TIMEOUT", "60"))
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class AiError(RuntimeError):
    """Anything that stopped us getting a usable answer. Shown to the user, so
    messages never include credentials or account ids."""


def _cf_creds() -> tuple[str, str] | None:
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    return (account, token) if account and token else None


def provider() -> str | None:
    """Which service to use, or None when nothing usable is configured."""
    want = os.environ.get("PANEL_AI_PROVIDER", "").strip().lower()
    have = {"cloudflare": _cf_creds() is not None,
            "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY"))}
    if want:
        return want if have.get(want) else None
    return next((name for name in ("cloudflare", "anthropic") if have[name]), None)


def model() -> str | None:
    which = provider()
    if which is None:
        return None
    default = CF_MODEL if which == "cloudflare" else CLAUDE_MODEL
    return os.environ.get("PANEL_AI_MODEL") or default


def can_draw_pictures() -> bool:
    """Still pictures come from a Workers AI image model; Claude has none."""
    return provider() == "cloudflare"


# --- text -------------------------------------------------------------------


def _extract_json(text: str) -> dict:
    """The JSON object in a reply, tolerating a code fence or a stray sentence
    around it, which smaller models add however firmly they are told not to."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reply contained no JSON object")
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the reply was not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("the reply was not a JSON object")
    return value


def ask_json(system: str, prompt: str, parse: Callable[[dict], T], *,
             schema: dict | None = None, max_tokens: int = 4000, think: bool = False) -> T:
    """Ask for a JSON object and return `parse(object)`.

    `parse` raises ValueError to reject a reply (pydantic's ValidationError is
    one). The first rejection is retried with the reason; the second is an
    AiError. `think` lets a Workers AI model reason first: slower and dearer, worth
    it for designing something and not for picking from a list.
    """
    which = provider()
    if which is None:
        raise AiError("no AI credentials on the server")
    call = _ask_cloudflare if which == "cloudflare" else _ask_claude

    message = prompt
    for attempt in (1, 2):
        text = call(system, message, schema, max_tokens, think)
        try:
            return parse(_extract_json(text))
        except ValueError as exc:
            reason = str(exc)[:600]
            log.warning("unusable reply from %s (try %d): %s", model(), attempt, reason)
            message = (f"{prompt}\n\nYour previous answer could not be used:\n{reason}\n"
                       "Answer again with one corrected JSON object.")
    raise AiError("the model's answer could not be used — try rewording it")


def _cf_post(path: str, **kwargs):
    import requests  # server-only dep, already used by the weather overlay

    creds = _cf_creds()
    if creds is None:
        raise AiError("no Cloudflare credentials on the server")
    account, token = creds
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/{path}"
    try:
        res = requests.post(url, headers={"Authorization": f"Bearer {token}"},
                            timeout=TIMEOUT_S, **kwargs)
    except requests.Timeout as exc:
        raise AiError("cloudflare took too long to answer") from exc
    except requests.RequestException as exc:
        # The exception text contains the URL, and so the account id.
        raise AiError(f"could not reach cloudflare ({type(exc).__name__})") from exc
    try:
        body = res.json()
    except ValueError:
        body = None
    if not res.ok or not isinstance(body, dict):
        raise AiError(f"cloudflare: {_cf_error(res.status_code, body)}")
    return body


def _cf_error(status: int, body) -> str:
    if status in (401, 403) and not (isinstance(body, dict) and body.get("errors")):
        return f"not authorized ({status}) — check the API token"
    errors = body.get("errors") if isinstance(body, dict) else None
    first = errors[0] if isinstance(errors, list) and errors else None
    detail = first.get("message") if isinstance(first, dict) else None
    return f"{str(detail)[:200]} ({status})" if detail else f"request failed ({status})"


def _ask_cloudflare(system: str, prompt: str, schema: dict | None, max_tokens: int,
                    think: bool) -> str:
    if schema is not None:
        system += ("\n\nAnswer with one JSON object and nothing else. It must match "
                   f"this JSON Schema:\n{json.dumps(schema, separators=(',', ':'))}")
    body = _cf_post("v1/chat/completions", json={
        "model": model(),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt}],
        "max_completion_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": think},
    })
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        text = None
    if isinstance(text, dict):      # JSON mode may hand back a parsed object
        return json.dumps(text)
    return text or ""               # empty -> rejected by _extract_json, retried


def _ask_claude(system: str, prompt: str, schema: dict | None, max_tokens: int,
                think: bool) -> str:      # Claude decides for itself; see EFFORT
    try:
        import anthropic  # server-only dep; the engine and daemon never import this
    except ImportError as exc:
        raise AiError("the `anthropic` package is not installed") from exc

    output: dict = {"effort": EFFORT}
    if schema is not None:
        output["format"] = {"type": "json_schema", "schema": schema}
    client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=1)
    try:
        response = client.messages.create(
            model=model(), max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": prompt}], output_config=output,
        )
    except anthropic.APIError as exc:
        raise AiError(f"claude: {exc}") from exc
    if response.stop_reason == "refusal":
        raise AiError("claude declined that one")
    return next((b.text for b in response.content if b.type == "text"), "")


def facing(png: bytes) -> str | None:
    """Which way a drawn subject faces, "left" or "right"; None if that's unclear.
    Image models ignore "facing right" about half the time, so we look."""
    url = "data:image/png;base64," + base64.b64encode(png).decode()
    try:
        body = _cf_post("v1/chat/completions", json={
            "model": CF_MODEL,      # must be one that can see
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "text", "text": "Which side of this picture is the subject's front "
                 "(its face, nose or headlights) on? Answer with one word: left, right, "
                 "or neither."}]}],
            "max_completion_tokens": 20,
            "chat_template_kwargs": {"enable_thinking": False},
        })
        word = str(body["choices"][0]["message"]["content"]).strip(" .\n").lower()
    except (AiError, KeyError, IndexError, TypeError) as exc:
        log.warning("couldn't tell which way it faces: %s", exc)
        return None     # a backwards fish is better than no fish
    return word if word in ("left", "right") else None


# --- pictures ---------------------------------------------------------------


def draw_picture(prompt: str, width: int, height: int) -> bytes:
    """A still image for `prompt`, as encoded bytes. The caller decodes them and
    must treat them as untrusted."""
    if not can_draw_pictures():
        raise AiError("pictures need Cloudflare credentials")
    image_model = os.environ.get("PANEL_AI_IMAGE_MODEL") or CF_IMAGE_MODEL
    # This model takes multipart form data, not JSON.
    fields = {"prompt": prompt, "width": str(width), "height": str(height)}
    body = _cf_post(f"run/{image_model}",
                    files={key: (None, value) for key, value in fields.items()})
    result = body.get("result")
    encoded = result.get("image") if isinstance(result, dict) else None
    if not isinstance(encoded, str) or len(encoded) > MAX_IMAGE_BYTES * 4 // 3 + 4:
        raise AiError("cloudflare returned no usable picture")
    try:
        return base64.b64decode(encoded)
    except ValueError as exc:
        raise AiError("cloudflare returned no usable picture") from exc
