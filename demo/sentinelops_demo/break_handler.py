"""The break function's Lambda handler: POST /api/break, behind CloudFront's OAC (web/src/api/contract.ts).

A visitor's only input is the choice of one of three modes. The body is at
most 64 bytes, refused before it's parsed if longer, and must be exactly
{"mode": <one of the three>}; anything else is a 400 that repeats nothing.

No visitor-controlled text in a log line (the user's call, 2026-11-23): each
request logs one typed line of fixed values only (the route from a fixed set,
the mode as its value or "invalid", the reason, counts, fixed notes, the
status, the time) and an exception's type, never its message, which can repeat
the input. Never the path, the query, a header, the body, the address, or its
HMAC. Every answer is no-store, with the edge's security headers (handler.respond).
"""

import base64
import binascii
import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, get_args

from .breaks import VIEWER_HEADER, Breaker, Outcome, Salts, answer
from .contract import MAX_BREAK_BODY_BYTES, BreakReason, ErrorBody, Mode
from .handler import respond

PATH = "/api/break"
MODES: frozenset[str] = frozenset(get_args(Mode))
# A base64 body longer than this decodes past the cap: refused without decoding it.
MAX_ENCODED_CHARS = 4 * ((MAX_BREAK_BODY_BYTES + 2) // 3)
STATUS: dict[BreakReason, int] = {
    "started": 200,
    "busy": 409,
    "cooldown": 429,
    "visitor_day": 429,
    "daily": 429,
    "monthly": 429,
    "paused": 503,
    "unavailable": 503,
}

_breaker: Breaker | None = None


class ControllerFailed(Exception):
    """The fault controller raised, or answered something that isn't its answer."""


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return serve(event, _ready)


def serve(event: dict[str, Any], breaker: Callable[[], Breaker]) -> dict[str, Any]:
    started = time.monotonic()
    route = "break" if event.get("rawPath") == PATH else "unknown"
    mode: str | None = None
    outcome: Outcome | None = None
    error = None
    try:
        headers = event.get("headers")
        headers = headers if isinstance(headers, dict) else {}
        if route == "unknown":
            reply, reason = _error(404, "not_found")
        elif event.get("requestContext", {}).get("http", {}).get("method") != "POST":
            reply, reason = _error(405, "method")
        elif not _json_type(headers.get("content-type")):
            reply, reason = _error(400, "invalid")
        else:
            body = _body(event)
            if body is None:
                reply, reason = _error(400, "invalid")
            elif len(body) > MAX_BREAK_BODY_BYTES:
                reply, reason = _error(413, "too_large")
            else:
                mode = _mode(body) or "invalid"
                if mode == "invalid":
                    reply, reason = _error(400, "invalid")
                else:
                    outcome = breaker().start(mode, headers.get(VIEWER_HEADER))  # type: ignore[arg-type]
                    reason = outcome.answer.reason
                    reply = respond(STATUS[outcome.answer.reason], outcome.answer, None)
    # The edge of the function: anything is caught, and its type is all that's logged.
    except Exception as e:  # noqa: BLE001
        error = type(e).__name__
        reason = "unavailable"
        if mode in MODES:
            reply = respond(503, answer("unavailable"), None)
        else:
            reply = respond(503, ErrorBody(error="unavailable"), None)
    line: dict[str, Any] = {
        "event": "break",
        "route": route,
        "mode": mode,
        "reason": reason,
        "status": reply["statusCode"],
        "ms": round((time.monotonic() - started) * 1000),
    }
    if outcome is not None and outcome.used_today is not None:
        line["today"], line["month"] = outcome.used_today, outcome.used_month
    if outcome is not None and outcome.notes:
        line["notes"] = outcome.notes
    if error is not None:
        line["error"] = error
    print(json.dumps(line))
    return reply


def _error(code: int, error: str) -> tuple[dict[str, Any], str]:
    return respond(code, ErrorBody(error=error), None), error  # type: ignore[arg-type]


def _json_type(value: Any) -> bool:
    """Content-Type application/json, with or without parameters (the edge requires it too)."""
    return isinstance(value, str) and value.split(";", 1)[0].strip().lower() == "application/json"


def _body(event: dict[str, Any]) -> bytes | None:
    """The body's bytes, or None if there's none or it isn't readable; a long one is cut, unread, past the cap."""
    body = event.get("body")
    if not isinstance(body, str):
        return None
    if event.get("isBase64Encoded") is True:
        if len(body) > MAX_ENCODED_CHARS:
            return b"x" * (MAX_BREAK_BODY_BYTES + 1)  # too large: never decoded
        try:
            return base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError):
            return None
    if len(body) > MAX_BREAK_BODY_BYTES:
        return b"x" * (MAX_BREAK_BODY_BYTES + 1)  # too large, whatever it encodes to
    try:
        return body.encode("utf-8")
    except UnicodeEncodeError:
        return None  # a lone surrogate


def _mode(body: bytes) -> str | None:
    """The mode, if the body is exactly {"mode": <one of the three>}; else None. Nothing parsed is kept."""
    try:
        found = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError:  # bad UTF-8, bad JSON, or a repeated key; its message and .doc hold the body
        return None
    if isinstance(found, dict) and found.keys() == {"mode"} and isinstance(found["mode"], str) and found["mode"] in MODES:
        return str(found["mode"])
    return None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a repeated key")
    return dict(pairs)


def _ready() -> Breaker:
    """The function's clients, made once per instance."""
    global _breaker
    if _breaker is None:
        import boto3  # the Lambda runtime's
        from botocore.config import Config

        from .store import Store, Tables

        db = boto3.client("dynamodb")
        tables = Tables.from_env()
        # One attempt: a retried break that had landed would find its own fault, read as a
        # refusal, and release a live fault's claims.
        functions = boto3.client("lambda", config=Config(connect_timeout=2, read_timeout=15, retries={"total_max_attempts": 1}))
        name = os.environ["CONTROLLER_FUNCTION"]

        def controller(payload: dict[str, str]) -> dict[str, Any]:
            response = functions.invoke(FunctionName=name, InvocationType="RequestResponse", Payload=json.dumps(payload).encode("ascii"))
            if response.get("FunctionError") is not None:
                raise ControllerFailed("the controller raised")
            found = json.loads(response["Payload"].read())
            if not isinstance(found, dict):
                raise ControllerFailed("not the controller's answer")
            return found

        _breaker = Breaker(db, tables, Store(db, tables), Salts(db, tables.demo), controller, lambda: datetime.now(UTC))
    return _breaker
