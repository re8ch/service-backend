"""Machine-callable view of the existing authenticated Secretary reads."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

READ_PATHS = {
    "/v1/interactions/{interaction_id}",
    "/v1/topology",
    "/v1/discrepancies",
    "/v1/event-stream",
}


class ObservationRow(BaseModel):
    seq: int
    adopted: bool
    observation: dict[str, Any]


class InteractionRead(BaseModel):
    interaction_id: str
    observations: list[ObservationRow]


class DiscrepancyRead(BaseModel):
    items: list[dict[str, Any]]


class EventRow(BaseModel):
    seq: int = Field(ge=1)
    event: dict[str, Any]


class EventPage(BaseModel):
    items: list[EventRow]
    next_after_seq: int = Field(ge=0)


def read_openapi(app: FastAPI) -> dict[str, Any]:
    routes = [route for route in app.routes if isinstance(route, APIRoute)
              and route.path in READ_PATHS and route.methods == {"GET"}]
    if {route.path for route in routes} != READ_PATHS:
        raise RuntimeError("Secretary read contract is incomplete")
    return get_openapi(
        title="Siren Secretary evidence reads", version="1.0.0", routes=routes,
        description="Read existing private interaction and notification evidence. "
                    "This instance's query token grants access to its evidence scope; "
                    "it is not a per-user or cross-tenant authorization system. "
                    "An observed delivery fact does not establish human ACK or recovery.",
    )


def install_read_reference(app: FastAPI) -> None:
    @app.get("/v1/read/openapi.json", include_in_schema=False)
    def schema(request: Request) -> JSONResponse:
        document = read_openapi(app)
        document["servers"] = [{"url": request.scope.get("root_path") or "/"}]
        return JSONResponse(document)

    @app.get("/v1/read/scalar", include_in_schema=False, response_class=HTMLResponse)
    def scalar() -> HTMLResponse:
        # No third-party request proxy or persistent browser credential storage.
        return HTMLResponse('''<!doctype html><html><head><meta charset="utf-8">
<title>Siren Secretary evidence reads</title></head><body><div id="app"></div>
<script src="https://cdn.jsdelivr.net/npm/@scalar/api-reference@1.87.0/dist/browser/standalone.js" integrity="sha384-+sgZYb2eSTs2GLw3iFI0qYbCoogQntMNTpDj7r+JdL53zyrzVGjlh2zhF9SPmc7M" crossorigin="anonymous"></script>
<script>Scalar.createApiReference('#app', {url: './openapi.json',
  persistAuth: false, telemetry: false, proxyUrl: '',
  hideClientButton: true});</script></body></html>''')
