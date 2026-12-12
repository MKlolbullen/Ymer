"""Text as PostgreSQL can store it.

PostgreSQL has no way to hold two kinds of character in a text or JSON value, and the
driver refuses the statement:

- NUL (U+0000). It comes along in a paste, or in a file from another program.
- Half of a surrogate pair (U+D800 to U+DFFF), which JSON can spell (``"\\ud800"``) but
  which is not a character and cannot be encoded.

Nothing people write means to contain either, so text is taken without them at the places
it comes in: request bodies (:func:`ymer.api.validation.parse_body`), imported files
(:mod:`ymer.importing.bundle`) and the text read out of a live page (:mod:`ymer.content`).
Binary content, such as a page's Yjs state or an uploaded file, is never changed.
"""

import re
from typing import Any

NUL = "\x00"
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


def storable_text(text: str) -> str:
    """``text`` without the characters PostgreSQL cannot store."""
    if text.isascii() and NUL not in text:
        return text  # nearly always
    return _UNSTORABLE.sub("", text)


def storable(value: Any) -> Any:
    """``value`` (anything JSON holds) with its text and its keys made storable.

    Lists and objects are copied, never changed."""
    if isinstance(value, str):
        return storable_text(value)
    if not isinstance(value, list | dict):
        return value
    # A loop, not recursion: the JSON parser reads deeper than Python will recurse.
    out: list[Any] = [None]
    todo: list[tuple[Any, Any, Any]] = [(out, 0, value)]  # (copy to fill, where, original)
    while todo:
        into, where, original = todo.pop()
        if isinstance(original, str):
            into[where] = storable_text(original)
        elif isinstance(original, list):
            into[where] = copy = [None] * len(original)
            todo.extend((copy, i, item) for i, item in enumerate(original))
        elif isinstance(original, dict):
            into[where] = made = {}
            # Popped last to first, so pushed in reverse: keys keep their order.
            todo.extend(
                (made, storable_text(key) if isinstance(key, str) else key, item)
                for key, item in reversed(original.items())
            )
        else:
            into[where] = original
    return out[0]
