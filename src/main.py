from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.auth import ToolError
from src.store import DataStore
from src.tools import TOOL_HANDLERS, TOOL_SPECS, validate_tool_args

app = FastAPI(title="Alcovia Assistant Tool Layer", version="1.0.0")
store = DataStore()


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "ok": False,
            "error": {
                "code": "invalid_request",
                "message": f"Invalid request payload: {exc.errors()[0].get('msg', 'bad request')}",
            },
        },
    )


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "alcovia-tool-layer",
        "endpoints": {
            "tools": "GET /tools",
            "call_tool": "POST /tools/{tool_name}",
            "reset": "POST /reset",
            "docs": "GET /docs",
        },
    }


@app.get("/tools")
def get_tools() -> dict[str, Any]:
    return {"tools": TOOL_SPECS}


@app.post("/tools/{tool_name}")
async def call_tool(tool_name: str, request: Request) -> JSONResponse:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "error": {
                    "code": "not_found",
                    "message": f"Unknown tool '{tool_name}'.",
                },
            },
        )

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": {"code": "invalid_request", "message": "Request body must be valid JSON."}},
        )

    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": {"code": "invalid_request", "message": "Request body must be a JSON object."}},
        )

    if "args" not in payload or not isinstance(payload["args"], dict):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": {"code": "invalid_request", "message": "'args' must be provided as a JSON object."}},
        )

    try:
        validate_tool_args(tool_name, payload["args"])
        data = handler(payload.get("caller_id"), payload.get("role"), payload["args"], store)
        return JSONResponse(status_code=200, content={"ok": True, "data": data})
    except ToolError as err:
        return JSONResponse(
            status_code=200,
            content={"ok": False, "error": {"code": err.code, "message": err.message}},
        )


@app.post("/reset")
def reset_state() -> dict[str, Any]:
    store.reset(clear_log=True)
    return {"ok": True, "data": {"reset": True}}
