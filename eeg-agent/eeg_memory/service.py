from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .memory import RevisionConflict
from .workflow import Analysis, Identifier, Resume, Revoke, open_lab


def http_app(db_dir: Path) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with open_lab(db_dir) as lab:
            app.state.lab = lab
            yield

    app = FastAPI(title="EEG Agent Memory Lab", lifespan=lifespan)

    @app.exception_handler(RevisionConflict)
    async def conflict(request: Request, exc: RevisionConflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(KeyError)
    async def missing(request: Request, exc: KeyError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.post("/analysis")
    def analyze(body: Analysis, request: Request):
        return request.app.state.lab.analyze(body)

    @app.get("/analysis/{project}/{thread}")
    def status(project: Identifier, thread: Identifier, request: Request):
        return request.app.state.lab.status(project, thread)

    @app.post("/review")
    def resume(body: Resume, request: Request):
        return request.app.state.lab.resume(body)

    @app.get("/memory/{project}/{record}")
    def read_memory(project: Identifier, record: Identifier, request: Request):
        return request.app.state.lab.get_memory(project, record)

    @app.post("/memory/revoke")
    def revoke(body: Revoke, request: Request):
        return request.app.state.lab.revoke(body)

    return app


def run_mcp(db_dir: Path):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("eeg-memory-lab")

    @server.tool()
    def analyze_eeg(body: Analysis) -> dict[str, Any]:
        """Measure a bundled synthetic EEG window. remember=true pauses for an explicit review."""
        return lab.analyze(body)

    @server.tool()
    def read_protocol(project: Identifier, record: Identifier) -> dict[str, Any]:
        """Read the current protocol revision for a project and recording profile."""
        return lab.get_memory(project, record)

    @server.tool()
    def analysis_status(project: Identifier, thread: Identifier) -> dict[str, Any]:
        """Read a workflow state and any pending review. The operator can review separately via CLI."""
        return lab.status(project, thread)

    with open_lab(db_dir) as lab:
        server.run(transport="stdio")
