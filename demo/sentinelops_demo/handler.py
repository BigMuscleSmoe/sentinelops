"""The read function's Lambda handler: GET /api/live, /api/incidents, /api/incidents/{id}, behind CloudFront's OAC.

Every answer is JSON with its Cache-Control, which the edge caches by (the
contract's TTLs), and the edge's security headers, refusals included. Nothing a request carries reaches a log line: each request
logs one typed line, the route from a fixed set, the status, and the time; an
exception logs its type only, never its message, which can repeat the input.
"""

import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from .contract import INCIDENT_ID, SECURITY_HEADERS, ErrorBody
from .documents import Documents

LIVE_S, IDLE_S, OPEN_S, SETTLED_S = 2, 15, 2, 300
INCIDENT_PATH = re.compile(r"/api/incidents/([^/]{1,64})", re.ASCII)
METHODS = ("GET", "HEAD")

_documents: Documents | None = None


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return serve(event, _ready)


def serve(event: dict[str, Any], documents: Callable[[], Documents]) -> dict[str, Any]:
    started = time.monotonic()
    route = "unknown"
    error = None
    try:
        route, incident_id = _route(event.get("rawPath"))
        method = event.get("requestContext", {}).get("http", {}).get("method")
        if route == "unknown":
            answer = respond(404, ErrorBody(error="not_found"), IDLE_S)
        elif method not in METHODS:
            answer = respond(405, ErrorBody(error="method"), IDLE_S)
        elif route == "live":
            live, is_live = documents().live()
            answer = respond(200, live, LIVE_S if is_live else IDLE_S)
        elif route == "incidents":
            answer = respond(200, documents().incidents(), IDLE_S)
        elif incident_id is None or not INCIDENT_ID.fullmatch(incident_id):
            answer = respond(404, ErrorBody(error="not_found"), IDLE_S)
        else:
            found = documents().incident(incident_id)
            if found is None:
                answer = respond(404, ErrorBody(error="not_found"), IDLE_S)
            else:
                detail, settled = found
                answer = respond(200, detail, SETTLED_S if settled else OPEN_S)
    # The edge of the function: anything is caught, and its type is all that's logged.
    except Exception as e:  # noqa: BLE001
        error = type(e).__name__
        answer = respond(503, ErrorBody(error="unavailable"), None)
    line: dict[str, Any] = {
        "event": "read",
        "route": route,
        "status": answer["statusCode"],
        "ms": round((time.monotonic() - started) * 1000),
    }
    if error is not None:
        line["error"] = error
    print(json.dumps(line))
    return answer


def _route(path: Any) -> tuple[str, str | None]:
    """The route's fixed name, and the incident's ID for that route (never logged)."""
    if path == "/api/live":
        return "live", None
    if path == "/api/incidents":
        return "incidents", None
    if isinstance(path, str) and (found := INCIDENT_PATH.fullmatch(path)):
        return "incident", found[1]
    return "unknown", None


def respond(code: int, body: BaseModel, max_age: int | None) -> dict[str, Any]:
    """Every answer either function makes (the break function uses this one too).

    The security headers go on each, since the edge's viewer-response function adds
    them only to an answer under 400; on those it sets the same values over these.
    """
    return {
        "statusCode": code,
        "headers": {
            "content-type": "application/json",
            "cache-control": "no-store" if max_age is None else f"max-age={max_age}",
            **SECURITY_HEADERS,
        },
        "body": body.model_dump_json(by_alias=True),
    }


def _ready() -> Documents:
    """The function's clients and tables, made once per instance."""
    global _documents
    if _documents is None:
        import boto3  # the Lambda runtime's

        from .metrics import Reader
        from .store import Store, Tables
        from .texts import Cleaner

        _documents = Documents(
            Store(boto3.client("dynamodb"), Tables.from_env()),
            Reader(boto3.client("cloudwatch")),
            Cleaner(os.environ["ACCOUNT_ID"]),
            lambda: datetime.now(UTC),
        )
    return _documents
