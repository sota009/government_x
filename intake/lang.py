"""Which language a request is answered in, decided from the request text alone.

A request with any Japanese character (kana or kanji) is handled exactly as before, in Japanese.
Anything else gets an English specification, English refusals and English pull request text.
The choice is a fixed rule on the text: nothing in the request can ask for another language.
"""
from __future__ import annotations

import re

from .errors import IntakeError

JA, EN = "ja", "en"
_JAPANESE = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]")

# English wording for the refusals the intake shows or posts, by error code.
EN_MESSAGES = {
    "not_public": "Confirm that the request may be public and tick the box.",
    "bad_request": "The request could not be read. Enter it again.",
    "too_short": "The request is empty or too short. Describe what should be built.",
    "too_long": "The request is too long. Shorten it and submit it again.",
    "bad_characters": "The request contains control characters that cannot be handled.",
    "secret_detected": "The request looks like it contains a credential, so it was not accepted. "
                       "Submit only requests that may be public.",
    "agent_api_unclear": (
        "It could not be determined whether this request asks for a way for a personal AI to file procedures "
        "through an API. It will not be built as a screen-only request. To build it, say so in one sentence, "
        "for example \"a resident's personal AI can file a move-in (or childbirth) notification through an API\"; "
        "otherwise remove the sentences that mention the API or AI agents."
    ),
    "agent_api_unsupported": (
        "Only move-in and childbirth are available as procedures a personal AI can file through an API. "
        "It will not be built as a screen-only request. Rewrite the request with move-in or childbirth."
    ),
    "agent_unavailable": "Claude Code was not found. Check the server configuration.",
    "agent_timeout": "Formatting did not finish in time. Try again.",
    "agent_failed": "Formatting failed. Try again.",
    "agent_bad_output": "The formatted result did not have the expected shape. Try again.",
    "gov_pack_unavailable": "The rules for the government capabilities could not be loaded.",
    "unknown_request": "This request has not been formatted yet. Start again from formatting.",
    "formatter": "Formatting was tried several times and did not complete.",
}


def request_language(text: object) -> str:
    return JA if isinstance(text, str) and _JAPANESE.search(text) else EN


def localized(exc: IntakeError, lang: str, code: str = "") -> IntakeError:
    """The same refusal with English wording when the request is English (and a wording exists)."""
    message = EN_MESSAGES.get(code or exc.code) if lang == EN else None
    return exc if message is None else IntakeError(exc.code, message, exc.status, exc.detail)
