"""Where each credential may be sent, as decided by the server and never by a graph."""

from __future__ import annotations

import os

import httpx

from .config import ENV_PREFIX, setting

KEY_DESTINATIONS = f"{ENV_PREFIX}_KEY_DESTINATIONS"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
HUGGING_FACE_URL = "https://huggingface.co"
BUILT_IN_DESTINATIONS = {
    ("OPENROUTER_API_KEY", OPENROUTER_BASE_URL),
    ("HF_TOKEN", HUGGING_FACE_URL),
    ("HUGGING_FACE_HUB_TOKEN", HUGGING_FACE_URL),
}


def _plain_url(raw_url: str) -> str:
    """Normalize one base URL with the same parser that sends the request."""

    raw_url = raw_url.strip()
    try:
        url = httpx.URL(raw_url)
    except httpx.InvalidURL as exc:
        raise ValueError("not a valid URL") from exc
    if url.scheme not in {"http", "https"} or not url.host:
        raise ValueError("not an http or https URL")
    if url.userinfo or any(character in raw_url for character in "?#,") or raw_url.split() != [
        raw_url
    ]:
        raise ValueError("not a plain base URL")
    return str(url).rstrip("/")


def _allowed_destinations() -> set[tuple[str, str]]:
    """Return the built-in and configured pairs of variable name and base URL."""

    allowed = set(BUILT_IN_DESTINATIONS)
    entries = [entry.strip() for entry in setting("KEY_DESTINATIONS").split(",")]
    for position, entry in enumerate(entries, start=1):
        if not entry:
            continue
        name, _, raw_url = entry.partition("=")
        try:
            allowed.add((name.strip(), _plain_url(raw_url)))
        except ValueError:
            # The entry is not echoed: a key pasted here by mistake must stay out of errors.
            raise ValueError(
                f"Entry {position} in {KEY_DESTINATIONS} is not valid. Write each entry as "
                "VARIABLE_NAME=https://host/v1, separate entries with commas, and restart "
                "Glitchlab."
            ) from None
    return allowed


def credential_for(variable: str, base_url: str) -> str | None:
    """Read a credential only when the server allows it to go to this base URL."""

    try:
        destination = _plain_url(base_url)
    except ValueError:
        raise ValueError(
            "A node that uses an API key needs a plain http or https base URL, with no "
            "login, query, fragment, comma or spaces in it."
        ) from None
    if (variable, destination) not in _allowed_destinations():
        raise ValueError(
            f"Glitchlab did not send {variable} to {destination}, because that pair is not "
            f"allowed. If you trust that address with this key, add {variable}={destination} "
            f"to {KEY_DESTINATIONS} and restart Glitchlab."
        )
    return os.getenv(variable)
