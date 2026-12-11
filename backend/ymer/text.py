"""Text as PostgreSQL can store it.

PostgreSQL has no way to hold the NUL character (U+0000) in a text or JSON value: the
driver refuses the statement. Nothing people write means to contain one (it comes along
in a paste, or in a file from another program), so text is taken without it at the
places it comes in: request bodies (:func:`ymer.api.validation.parse_body`), imported
files (:mod:`ymer.importing.bundle`) and the text read out of a live page
(:mod:`ymer.content`). Binary content, such as a page's Yjs state or an uploaded file,
is never changed.
"""

from typing import Any

NUL = "\x00"


def without_nul(value: Any) -> Any:
    """``value`` (anything JSON holds) with NUL removed from its text and its keys."""
    if isinstance(value, str):
        return value.replace(NUL, "") if NUL in value else value
    if isinstance(value, list):
        return [without_nul(item) for item in value]
    if isinstance(value, dict):
        return {without_nul(key): without_nul(item) for key, item in value.items()}
    return value
