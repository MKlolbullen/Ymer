"""Request-body parsing with Pydantic. Invalid bodies become a 422 JSON error."""

from typing import Annotated

from flask import request
from pydantic import BaseModel, Field, ValidationError
from werkzeug.exceptions import BadRequest, UnprocessableEntity

from ymer.pages import MAX_POSITION
from ymer.text import storable

# A place in an order, as a body may send it: any number the column holds. One that it
# cannot hold would be a database error instead of an invalid body.
Position = Annotated[int, Field(ge=-MAX_POSITION - 1, le=MAX_POSITION)]


class InvalidBody(UnprocessableEntity):
    def __init__(self, errors: list[dict]):
        super().__init__("The request body is invalid.")
        self.errors = errors


def parse_body[M: BaseModel](model: type[M]) -> M:
    try:
        sent = request.get_json(silent=True)
    except RecursionError as exc:  # not the ValueError that "silent" covers
        raise BadRequest("The request body is nested too deeply.") from exc
    if sent is None:
        sent = {}
    # PostgreSQL cannot store NUL or half a surrogate pair, so no text is taken with them.
    data = storable(sent)
    if isinstance(sent, dict) and isinstance(sent.get("password"), str):
        # A password is hashed, never stored: it stays exactly as it was typed.
        data["password"] = sent["password"]
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = [
            {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
            for e in exc.errors(include_url=False, include_input=False)
        ]
        raise InvalidBody(errors) from exc
