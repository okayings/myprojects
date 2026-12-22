"""Operator transports for ApplicationService. HTTP stays on loopback."""

from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from mcp.server.fastmcp import FastMCP
from pydantic import Field, TypeAdapter

from .application import ApplicationService, JobRequest
from .asset_tools import AssetConfig, AssetTools
from .capture import CaptureConfig, CaptureService, LiveCaptureStart
from .clinician import ClinicianUpdate, WindowChange
from .contracts import ContractModel, Identifier, Role
from .identity_tools import IdentityTools
from .literature import LiteratureRequest
from .memory import RevisionConflict
from .model_client import DeepSeekClient, DeepSeekConfig
from .patient_workflow import PatientRegistry, PatientWorkflowRequest
from .reports import ReportRequest, ReportReview, report_html


class Review(ContractModel):
    approved: bool


class ExperienceReview(Review):
    operation: Identifier


class Correction(ContractModel):
    operation: Identifier
    text: str = Field(min_length=1,max_length=1200)


def http_app(app_service, operator_token):
    if len(operator_token) < 24:
        raise ValueError("Set EEGAGENT_OPERATOR_TOKEN with at least 24 characters.")

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            app_service.close()

    def authorized(authorization: Annotated[str,Header()] = ""):
        if not hmac.compare_digest(authorization.encode(),("Bearer "+operator_token).encode()):
            raise HTTPException(401,"Local operator authorization required.")
        return "local-operator"

    app = FastAPI(title="EEGAgent local operator",lifespan=lifespan,dependencies=[Depends(authorized)])

    @app.exception_handler(RevisionConflict)
    async def conflict(request: Request, exc: RevisionConflict):
        return JSONResponse({"detail":str(exc)},status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc: ValueError):
        return JSONResponse({"detail":"Invalid or unavailable EEGAgent operation."},status_code=422)

    @app.exception_handler(KeyError)
    async def missing(request: Request, exc: KeyError):
        return JSONResponse({"detail":"Unknown run or source."},status_code=404)

    @app.post("/v1/runs",status_code=202)
    def submit(body: JobRequest):
        return app_service.submit(body)

    @app.get("/v1/runs/{run_id}")
    def status(run_id: Identifier):
        return app_service.status(run_id)

    @app.post("/v1/patient-workflows", status_code=202)
    def start_patient_workflow(body: PatientWorkflowRequest):
        return app_service.patients.start(body)

    @app.get("/v1/patient-workflows/{workflow_id}")
    def patient_workflow_status(workflow_id: Identifier):
        return app_service.patients.status(workflow_id)

    @app.post("/v1/patient-workflows/{workflow_id}/resume")
    def resume_patient_workflow(workflow_id: Identifier):
        return app_service.patients.resume(workflow_id)

    @app.get("/v1/captures/{capture_id}")
    def capture_status(capture_id: Identifier):
        return app_service.capture_status(capture_id)

    @app.get("/v1/capture-sources")
    def capture_sources():
        return app_service.capture_sources()

    @app.post("/v1/captures", status_code=202)
    def start_capture(body: LiveCaptureStart):
        return app_service.start_live_capture(body)

    @app.post("/v1/captures/{capture_id}/stop")
    def stop_capture(capture_id: Identifier):
        return app_service.stop_live_capture(capture_id)

    @app.get("/v1/contexts/{record}")
    def capture_context(record: Identifier):
        return app_service.record_state(record)

    @app.post("/v1/contexts/{record}/events")
    def update_context(record: Identifier, body: ClinicianUpdate, actor: Annotated[str, Depends(authorized)]):
        return app_service.update_record_state(record, body, actor)

    @app.get("/v1/contexts/{record}/events")
    def context_events(record: Identifier, after: Annotated[int, Query(ge=0)] = 0):
        return app_service.record_state_events(record, after)

    @app.get("/v1/runs/{run_id}/conclusion")
    def current_conclusion(run_id: Identifier):
        return app_service.current_conclusion(run_id)

    @app.post("/v1/runs/{run_id}/window", status_code=202)
    def change_window(run_id: Identifier, body: WindowChange, actor: Annotated[str, Depends(authorized)]):
        return app_service.change_analysis_window(run_id, body, actor)

    @app.post("/v1/literature")
    def literature(body: LiteratureRequest):
        return app_service.search_literature(body)

    @app.post("/v1/runs/{run_id}/reports")
    def generate_report(run_id: Identifier, body: ReportRequest):
        return app_service.create_report(run_id, body)

    @app.get("/v1/reports/{report_id}")
    def read_report(report_id: Identifier):
        return app_service.reports.get(report_id)

    @app.post("/v1/reports/{report_id}/review")
    def review_report(report_id: Identifier, body: ReportReview, actor: Annotated[str, Depends(authorized)]):
        return app_service.reports.review(report_id, body, actor)

    @app.get("/v1/reports/{report_id}/html")
    def download_report(report_id: Identifier):
        return HTMLResponse(report_html(app_service.reports.get(report_id)), headers={
            "Content-Disposition": f'attachment; filename="EEGAgent-{report_id}.html"', "Cache-Control": "no-store",
        })

    @app.post("/v1/runs/{run_id}/cancel")
    def cancel(run_id: Identifier):
        return app_service.cancel(run_id)

    @app.post("/v1/runs/{run_id}/resume")
    def resume(run_id: Identifier):
        return app_service.resume(run_id)

    @app.post("/v1/runs/{run_id}/review")
    def review(run_id: Identifier, body: Review):
        return app_service.review(run_id,body.approved)

    @app.get("/v1/experience")
    def query(record: Identifier, role: Role, query: str, workflow_id: Identifier | None = None):
        return app_service.query_experience(record,role,query,workflow_id)

    @app.post("/v1/experience/{memory_id}/review")
    def review_memory(memory_id: Identifier, body: ExperienceReview):
        return app_service.review_experience(memory_id,body.operation,body.approved)

    @app.post("/v1/experience/{memory_id}/correct")
    def correct(memory_id: Identifier, body: Correction):
        return app_service.correct_experience(memory_id,body.operation,body.text)

    return app


def mcp_server(service):
    server = FastMCP("eeg-agent-operator")

    @server.tool()
    def submit_analysis(body: JobRequest) -> dict[str, Any]:
        """Queue a real EEG job in the configured project. Use an operation ID for retries."""
        return service.submit(body)

    @server.tool()
    def analysis_status(run_id: Identifier) -> dict[str, Any]:
        """Read a queued or completed job and its execution events."""
        return service.status(run_id)

    @server.tool()
    def start_patient_workflow(body: PatientWorkflowRequest) -> dict[str, Any]:
        """Start verification and then analysis for a backend-registered patient binding."""
        return service.patients.start(body)

    @server.tool()
    def patient_workflow_status(workflow_id: Identifier) -> dict[str, Any]:
        """Read the patient-workflow stage and evidence run references."""
        return service.patients.status(workflow_id)

    @server.tool()
    def resume_patient_workflow(workflow_id: Identifier) -> dict[str, Any]:
        """Resume a patient workflow without replacing its verification inputs."""
        return service.patients.resume(workflow_id)

    @server.tool()
    def capture_status(capture_id: Identifier) -> dict[str, Any]:
        """Read the configured capture session and block manifest."""
        return service.capture_status(capture_id)

    @server.tool()
    def start_capture(body: LiveCaptureStart) -> dict[str, Any]:
        """Queue capture from a registered LSL source, optionally auto_analyze='rms' after sealing."""
        return service.start_live_capture(body)

    @server.tool()
    def stop_capture(capture_id: Identifier) -> dict[str, Any]:
        """Request a graceful stop for an active LSL capture."""
        return service.stop_live_capture(capture_id)

    @server.tool()
    def current_conclusion(run_id: Identifier) -> dict[str, Any]:
        """Read the context version and completed tool evidence for a run."""
        conclusion = service.current_conclusion(run_id)
        observation = conclusion.pop("observation")
        if observation:
            conclusion["observation_ref"] = observation["event_id"]
        return conclusion

    @server.tool()
    def search_literature(body: LiteratureRequest) -> dict[str, Any]:
        """Search Crossref for eeg-artifacts, eeg-emotion, alzheimer-eeg or eeg-identity."""
        return service.search_literature(body)

    @server.tool()
    def generate_report(run_id: Identifier, body: ReportRequest) -> dict[str, Any]:
        """Create a local draft report from completed tool evidence and optional literature receipts."""
        report = service.create_report(run_id, body)
        return {key: report[key] for key in ("report_id", "run_id", "version", "context_revision", "status", "content_sha256")}

    @server.tool()
    def cancel_analysis(run_id: Identifier) -> dict[str, Any]:
        """Request cancellation at an execution boundary."""
        return service.cancel(run_id)

    @server.tool()
    def resume_analysis(run_id: Identifier) -> dict[str, Any]:
        """Resume an interrupted job with its original invocation ledger."""
        return service.resume(run_id)

    @server.tool()
    def query_experience(record: Identifier, role: Role, query: str, workflow_id: Identifier | None = None) -> dict[str, Any]:
        """Retrieve active experience for a configured emotion record."""
        return service.query_experience(record,role,query,workflow_id)

    # Human approvals use the protected HTTP operator interface.
    return server


def run(args):
    if not args.assets:
        raise ValueError("Supply the server-owned --assets registry.")
    project = TypeAdapter(Identifier).validate_python(args.project)
    token = os.getenv("EEGAGENT_OPERATOR_TOKEN","")
    if args.command == "agent-serve" and len(token) < 24:
        raise ValueError("Set EEGAGENT_OPERATOR_TOKEN before starting HTTP.")
    assets = AssetTools(AssetConfig.load(args.assets))
    captures = CaptureService(CaptureConfig.load(args.capture_config), assets) if args.capture_config else None
    identities = IdentityTools(args.identity_config) if args.identity_config else None
    registry = PatientRegistry.load(args.patient_bindings) if args.patient_bindings else None
    client = DeepSeekClient(DeepSeekConfig.load(Path(__file__).resolve().parents[1]))
    service = ApplicationService(args.db_dir,project,client,assets,identities=identities,
                                 memory_config=args.memory_config,captures=captures,patient_registry=registry)
    if args.command == "agent-mcp":
        try:
            mcp_server(service).run(transport="stdio")
        finally:
            service.close()
    else:
        import uvicorn
        uvicorn.run(http_app(service,token),host="127.0.0.1",port=args.port)
