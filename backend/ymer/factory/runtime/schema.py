"""Checking a tool's input against its JSON Schema, before anything runs.

Models send tool inputs as untrusted JSON. Built-in tools, skills and connector tools all
describe their input with a JSON Schema object; this checks the parts of JSON Schema that
tool schemas use in practice (types, required, enum, additionalProperties, nested
properties and array items). Anything it does not know (formats, patterns, $ref) is
left to the tool itself, which must still check what it is given.
"""

import math
from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}
MAX_DEPTH = 8


def _type_ok(value: Any, kind: str) -> bool:
    expected = _TYPES.get(kind)
    if expected is None:
        return True  # a type this checker does not know: leave it to the tool
    if kind in ("integer", "number") and isinstance(value, bool):
        return False  # JSON true is not a number, though Python says it is
    if kind == "integer" and isinstance(value, float):
        return math.isfinite(value) and value.is_integer()  # JSON 1.0 is an integer
    return isinstance(value, expected)


def json_equal(a: Any, b: Any) -> bool:
    """Equality as JSON sees it: true is not 1, but 1 is 1.0, at any depth."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def check(schema: Any, value: Any, where: str = "", depth: int = 0) -> str | None:
    """Why ``value`` does not match ``schema``, or None when it does (or cannot be told)."""
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        return None
    name = f"{where!r}" if where else "The tool input"
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if isinstance(kind, str) else []
    if kinds and not any(_type_ok(value, k) for k in kinds):
        if not where and "object" in kinds:
            return "The tool input must be a JSON object."
        return f"{name} must be {' or '.join(_article(k) for k in kinds)}."
    if (
        "enum" in schema
        and isinstance(schema["enum"], list)
        and not any(json_equal(value, option) for option in schema["enum"])
    ):
        return f"{name} must be one of {', '.join(str(v) for v in schema['enum'])}."
    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for key in schema.get("required") or []:
            if key not in value:
                return f"Missing {_join(where, key)!r}."
        for key, item in value.items():
            spec = props.get(key)
            if spec is None:
                if schema.get("additionalProperties") is False:
                    return f"Unknown field {_join(where, key)!r}."
                extra = schema.get("additionalProperties")
                if isinstance(extra, dict):
                    problem = check(extra, item, _join(where, key), depth + 1)
                    if problem:
                        return problem
                continue
            problem = check(spec, item, _join(where, key), depth + 1)
            if problem:
                return problem
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for n, item in enumerate(value):
            problem = check(schema["items"], item, f"{where}[{n}]", depth + 1)
            if problem:
                return problem
    return None


def _join(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _article(kind: str) -> str:
    return {"integer": "an integer", "array": "an array", "object": "an object"}.get(
        kind, f"a {kind}"
    )
