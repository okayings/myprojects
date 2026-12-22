"""Local EEGAgent workbench with account and preference storage."""

from argparse import ArgumentParser
from contextlib import asynccontextmanager, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

from .application import JobRequest, MatInputConfiguration, ReplayFileMatch, ReplayRequest
from .capture import LiveCaptureStart
from .clinician import ClinicianUpdate, WindowChange
from .contracts import Identifier, Role
from .literature import LiteratureRequest
from .memory import RevisionConflict
from .patient_workflow import PatientRegistry, PatientWorkflowRequest
from .reports import ReportRequest, ReportReview, report_html

COOKIE = "eeg_ui_session"
SESSION_AGE = 7 * 24 * 3600
WEB = Path(__file__).with_name("web")
DEFAULT_REPLAY_CONFIG = WEB.parents[1] / ".run" / "i11" / "replay-workbench.json"
MAX_EEG_FILE_BYTES = 128 * 1024 * 1024


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def password_digest(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()


class Login(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=8, max_length=128)


class Registration(Login):
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")


class Verification(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(pattern=r"^[0-9]{6}$")


class Preferences(BaseModel):
    pet: bool = True
    notifications: bool = True
    memory: bool = True
    model: Literal["deepseek-flash", "deepseek-pro"] = "deepseek-flash"
    budget: int = Field(default=16, ge=1, le=32)


class ClinicalMemoryQuery(BaseModel):
    record: Identifier
    role: Role
    query: str = Field(min_length=1, max_length=240)
    workflow_id: Identifier | None = None


def create_app(db_dir: Path, *, operator=None, operator_token="", replay=None) -> FastAPI:
    db_dir.mkdir(parents=True, exist_ok=True)
    if operator is not None and len(operator_token) < 24:
        raise ValueError("Set EEGAGENT_OPERATOR_TOKEN for the clinical workbench.")

    @contextmanager
    def database():
        conn = sqlite3.connect(db_dir / "accounts.sqlite", timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                email TEXT PRIMARY KEY, name TEXT NOT NULL, salt TEXT NOT NULL,
                password TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0,
                code TEXT, deadline INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                preferences TEXT
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY, email TEXT NOT NULL, expires INTEGER NOT NULL
            );
        """)

    def current_account(request: Request):
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        with database() as db:
            return db.execute("""
                SELECT accounts.* FROM sessions JOIN accounts USING (email)
                WHERE token = ? AND expires > ?
            """, (digest(token), time.time())).fetchone()

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if operator is not None:
                operator.close()
            if replay is not None:
                replay.close()

    app = FastAPI(title="EEGAgent 工作台", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "请核对填写内容后重试。"}, status_code=422)

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PUT"} and origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "请从当前工作台提交操作。"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path == "/" or request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith("/static/") and "v" not in request.query_params:
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.post("/api/register", status_code=201)
    def register(body: Registration):
        email = body.email.casefold()
        salt = secrets.token_hex(16)
        hashed = password_digest(body.password, salt)
        code = f"{secrets.randbelow(1_000_000):06d}"
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute("SELECT * FROM accounts WHERE email = ?", (email,)).fetchone()
            if pending and (pending["verified"] or not hmac.compare_digest(
                password_digest(body.password, pending["salt"]), pending["password"]
            )):
                raise HTTPException(409, "该邮箱已有账户。请登录或使用另一个邮箱。")
            code_hash = digest((pending["salt"] if pending else salt) + code)
            db.execute("""
                INSERT INTO accounts(email, name, salt, password, code, deadline) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(email) DO UPDATE SET code = excluded.code, deadline = excluded.deadline, attempts = 0
            """, (email, body.name.strip(), salt, hashed, code_hash, int(time.time()) + 600))
        return {"email": email, "local_code": code, "expires_in": 600}

    @app.post("/api/verify")
    def verify(body: Verification):
        error = None
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute("SELECT * FROM accounts WHERE email = ?", (body.email.casefold(),)).fetchone()
            if not account or account["verified"] or account["deadline"] <= time.time() or account["attempts"] >= 6:
                error = "验证码已失效，请返回注册页重新获取。"
            elif not hmac.compare_digest(account["code"], digest(account["salt"] + body.code)):
                db.execute("UPDATE accounts SET attempts = attempts + 1 WHERE email = ?", (account["email"],))
                error = "验证码不正确。"
            else:
                db.execute("UPDATE accounts SET verified = 1, code = NULL WHERE email = ?", (account["email"],))
        if error:
            raise HTTPException(400, error)
        return {"verified": True}

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        with database() as db:
            account = db.execute("SELECT * FROM accounts WHERE email = ?", (body.email.casefold(),)).fetchone()
        derived = password_digest(body.password, account["salt"] if account else "00" * 16)
        if not account or not hmac.compare_digest(derived, account["password"]):
            raise HTTPException(401, "邮箱或密码不正确。")
        if not account["verified"]:
            raise HTTPException(403, "请先完成账户验证。重新提交注册表单可获取新验证码。")
        token = secrets.token_urlsafe(32)
        with database() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ? OR token = ?",
                       (time.time(), digest(request.cookies.get(COOKIE, ""))))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (digest(token), account["email"], time.time() + SESSION_AGE))
        response.set_cookie(COOKIE, token, max_age=SESSION_AGE, httponly=True, samesite="strict")
        return {"name": account["name"], "email": account["email"]}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with database() as db:
            db.execute("DELETE FROM sessions WHERE token = ?", (digest(request.cookies.get(COOKIE, "")),))
        response.delete_cookie(COOKIE)
        return {"signed_out": True}

    @app.get("/api/session")
    def session(request: Request):
        account = current_account(request)
        return {"account": {"email": account["email"], "name": account["name"]} if account else None,
                **({"replay_enabled": True} if replay else {})}

    def replay_owner(request):
        if replay is None:
            raise HTTPException(503, "未配置登记 EEG 回放。")
        account = current_account(request)
        if account is None:
            raise HTTPException(401, "请先登录。")
        return digest(account["email"])

    @app.get("/api/replay/sources")
    def replay_sources(request: Request):
        replay_owner(request)
        return {"sources": replay.replay_sources()}

    @app.post("/api/replay/match")
    def replay_match(request: Request, body: ReplayFileMatch):
        replay_owner(request)
        return {"sources": replay.match_replay_file(body.sha256)}

    async def receive_eeg_file(request: Request, extension, ingest):
        owner = replay_owner(request)
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media != "application/octet-stream":
            raise HTTPException(415, f"请选择 {extension.upper()} 文件。")
        replay.input_folder.mkdir(parents=True, exist_ok=True)
        received = 0
        checksum = hashlib.sha256()
        with NamedTemporaryFile(dir=replay.input_folder, prefix="intake-", suffix="."+extension, delete=False) as upload:
            staged = Path(upload.name)
            try:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > MAX_EEG_FILE_BYTES:
                        raise HTTPException(413, "单个 EEG 文件不能超过 128 MB。")
                    upload.write(chunk)
                    checksum.update(chunk)
                if not received:
                    raise HTTPException(422, "EEG 文件为空。")
                upload.close()
                return await run_in_threadpool(ingest, owner, staged, checksum.hexdigest())
            except TimeoutError:
                raise HTTPException(503, "本机 EEG 文件读取超时，请重试。") from None
            finally:
                upload.close()
                staged.unlink(missing_ok=True)

    @app.post("/api/replay/inputs/edf", status_code=201)
    async def replay_edf_input(request: Request):
        try:
            return {"source": await receive_eeg_file(request, "edf", replay.ingest_edf if replay else None)}
        except RevisionConflict:
            raise
        except ValueError:
            raise HTTPException(422, "无法读取 EEG。请检查 EDF 是否完整、使用明确的电压单位并含至少一秒的有效信号。") from None

    @app.post("/api/replay/inputs/mat", status_code=201)
    async def replay_mat_input(request: Request):
        try:
            return await receive_eeg_file(request, "mat", replay.ingest_mat if replay else None)
        except RevisionConflict:
            raise
        except ValueError:
            raise HTTPException(422, "无法读取 MAT 中的二维数值矩阵。请检查文件格式和信号变量。") from None

    @app.post("/api/replay/inputs/mat/configure", status_code=201)
    def replay_configure_mat(request: Request, body: MatInputConfiguration):
        owner = replay_owner(request)
        try:
            return {"source": replay.configure_mat(owner, body)}
        except RevisionConflict:
            raise
        except TimeoutError:
            raise HTTPException(503, "本机 MAT 处理超时，请重试。") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/replay/runs", status_code=202)
    def replay_start(request: Request, body: ReplayRequest):
        owner = replay_owner(request)
        return replay.start_replay(body, owner)

    @app.get("/api/replay/runs")
    def replay_history(request: Request):
        owner = replay_owner(request)
        return {"runs": replay.replay_history(owner)}

    @app.get("/api/replay/runs/{run_id}")
    def replay_result(request: Request, run_id: Identifier):
        owner = replay_owner(request)
        return replay.replay_status(run_id, owner)

    @app.get("/api/preferences")
    def get_preferences(request: Request):
        account = current_account(request)
        if account is None:
            raise HTTPException(401, "请先登录。")
        return Preferences.model_validate_json(account["preferences"]) if account["preferences"] else Preferences()

    @app.put("/api/preferences")
    def put_preferences(body: Preferences, request: Request):
        account = current_account(request)
        if account is None:
            raise HTTPException(401, "请先登录。")
        with database() as db:
            db.execute("UPDATE accounts SET preferences = ? WHERE email = ?", (body.model_dump_json(), account["email"]))
        return body

    @app.get("/", include_in_schema=False)
    def index():
        page = (WEB / "index.html").read_text(encoding="utf-8")
        for name in ("workbench.css", "workbench.js"):
            version = hashlib.sha256((WEB / name).read_bytes()).hexdigest()[:16]
            page = page.replace(f'"/static/{name}"', f'"/static/{name}?v={version}"')
        if replay is not None:
            page = page.replace('data-replay-enabled="false"', 'data-replay-enabled="true"')
        return HTMLResponse(page)

    def clinical_account(request):
        if operator is None:
            raise HTTPException(503, "医护入口需要配置本地操作者服务。")
        account = current_account(request)
        token = request.headers.get("x-eeg-operator", "")
        if account is None or not hmac.compare_digest(token.encode(), operator_token.encode()):
            raise HTTPException(403, "请登录工作台并核对本地操作者令牌。")
        return account["email"]

    @app.exception_handler(RevisionConflict)
    async def clinical_conflict(_request: Request, _error: RevisionConflict):
        return JSONResponse({"detail": "状态或操作已更新。请核对最新版本后重试。"}, status_code=409)

    @app.exception_handler(ValueError)
    async def clinical_invalid(_request: Request, _error: ValueError):
        return JSONResponse({"detail": "记录与当前分析类型不兼容，或分析参数无法执行。"}, status_code=422)

    @app.exception_handler(KeyError)
    async def clinical_missing(_request: Request, _error: KeyError):
        return JSONResponse({"detail": "在本项目中找不到记录或任务。"}, status_code=404)

    @app.get("/api/clinical/session")
    def clinical_session(request: Request):
        return {"actor": clinical_account(request), "memory_enabled": operator.memory_config is not None,
                "capture_sources": operator.capture_sources(), "patient_bindings": operator.patients.available(),
                "history_requires_verification": operator.patients.requires_history_verification()}

    @app.post("/api/clinical/patient-workflows", status_code=202)
    def clinical_patient_workflow(body: PatientWorkflowRequest, request: Request):
        clinical_account(request)
        return operator.patients.start(body)

    @app.get("/api/clinical/patient-workflows/{workflow_id}")
    def clinical_patient_status(workflow_id: Identifier, request: Request):
        clinical_account(request)
        return operator.patients.status(workflow_id)

    @app.post("/api/clinical/patient-workflows/{workflow_id}/resume")
    def clinical_patient_resume(workflow_id: Identifier, request: Request):
        clinical_account(request)
        return operator.patients.resume(workflow_id)

    @app.post("/api/clinical/captures", status_code=202)
    def clinical_capture(body: LiveCaptureStart, request: Request):
        clinical_account(request)
        return operator.start_live_capture(body)

    @app.get("/api/clinical/captures/{capture_id}")
    def clinical_capture_status(capture_id: Identifier, request: Request):
        clinical_account(request)
        return operator.capture_status(capture_id)

    @app.get("/api/clinical/captures/{capture_id}/preview")
    def clinical_capture_preview(capture_id: Identifier, request: Request):
        clinical_account(request)
        return operator.capture_preview(capture_id)

    @app.post("/api/clinical/captures/{capture_id}/stop")
    def clinical_capture_stop(capture_id: Identifier, request: Request):
        clinical_account(request)
        return operator.stop_live_capture(capture_id)

    @app.post("/api/clinical/memory/query")
    def clinical_memory(request: Request, body: ClinicalMemoryQuery):
        clinical_account(request)
        return operator.query_experience(body.record, body.role, body.query, body.workflow_id)

    @app.post("/api/clinical/runs", status_code=202)
    def clinical_run(body: JobRequest, request: Request):
        clinical_account(request)
        return operator.submit(body)

    @app.get("/api/clinical/runs/{run_id}")
    def clinical_result(run_id: Identifier, request: Request):
        clinical_account(request)
        return operator.current_conclusion(run_id)

    @app.post("/api/clinical/runs/{run_id}/observation")
    def clinical_observation(run_id: Identifier, body: ClinicianUpdate, request: Request):
        actor = clinical_account(request)
        context = operator.current_conclusion(run_id)
        if context["revision"] is None:
            raise HTTPException(422, "身份核验任务使用独立输入，无法登记状态说明。")
        return operator.update_record_state(context["record"], body, actor)

    @app.post("/api/clinical/runs/{run_id}/window", status_code=202)
    def clinical_window(run_id: Identifier, body: WindowChange, request: Request):
        actor = clinical_account(request)
        return operator.change_analysis_window(run_id, body, actor)

    @app.post("/api/clinical/literature")
    def clinical_literature(body: LiteratureRequest, request: Request):
        clinical_account(request)
        return operator.search_literature(body)

    @app.post("/api/clinical/runs/{run_id}/reports")
    def clinical_report(run_id: Identifier, body: ReportRequest, request: Request):
        clinical_account(request)
        return operator.create_report(run_id, body)

    @app.get("/api/clinical/reports/{report_id}")
    def clinical_report_state(report_id: Identifier, request: Request):
        clinical_account(request)
        report = operator.reports.get(report_id)
        return {key: report[key] for key in ("report_id", "version", "context_revision", "status")}

    @app.post("/api/clinical/reports/{report_id}/review")
    def clinical_report_review(report_id: Identifier, body: ReportReview, request: Request):
        actor = clinical_account(request)
        return operator.reports.review(report_id, body, actor)

    @app.get("/api/clinical/reports/{report_id}/html")
    def clinical_report_html(report_id: Identifier, request: Request):
        clinical_account(request)
        return HTMLResponse(report_html(operator.reports.get(report_id)))

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app


def open_replay(config_path, database, edf_worker=None):
    from functools import partial

    from .analysis_policy import LocalReplayController
    from .application import ApplicationService
    from .asset_tools import AssetConfig, AssetTools
    from .identity_tools import IdentityTools, SealedIdentityTools
    from .model_assets import load_model_profiles

    if config_path is None:
        return ApplicationService(database, "registered-replay", LocalReplayController(),
                                  AssetTools.edf_only(edf_worker or sys.executable))
    config_path = config_path.resolve()
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    base = config_path.parent
    assets = AssetTools(AssetConfig.load(base/config["assets"]))
    identities = IdentityTools(base/config["identity_manifest"]) if config.get("identity_manifest") else None
    raw, raw_hashes = {}, {}
    if config.get("raw_identity"):
        from .preprocessing import read_recording

        profiles = base/config["model_profiles"]
        identity = load_model_profiles(profiles)["identity"]
        for entry in config["raw_identity"]:
            store = base/entry["store"]
            snapshot, _ = read_recording(store, entry["version"])
            record = snapshot.recording_ref
            if record in raw or (identities and record in identities.registered_records):
                raise ValueError("Duplicate raw EEG replay entry.")
            raw[record] = (snapshot.version, partial(SealedIdentityTools, profiles, store, snapshot, identity,
                                                     database/"prepared", entry["template"]))
            if snapshot.provenance == "registered_replay":
                raw_hashes[record] = snapshot.source_fingerprint
    return ApplicationService(database, "registered-replay", LocalReplayController(), assets,
                              identities=identities, replay_identities=raw, replay_raw_hashes=raw_hashes)


def choose_replay_config(requested, synthetic_only):
    if synthetic_only:
        return None
    return requested or (DEFAULT_REPLAY_CONFIG if DEFAULT_REPLAY_CONFIG.is_file() else None)


if __name__ == "__main__":
    import uvicorn

    parser = ArgumentParser(description="启动本地 EEGAgent 工作台")
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--db-dir", type=Path, default=Path(".run/ui"))
    parser.add_argument("--operator-project", type=str)
    parser.add_argument("--operator-db-dir", type=Path, default=Path(".run/operator"))
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--capture-config", type=Path)
    parser.add_argument("--identity-config", type=Path)
    parser.add_argument("--patient-bindings", type=Path)
    parser.add_argument("--memory-config", type=Path)
    replay_options = parser.add_mutually_exclusive_group()
    replay_options.add_argument("--replay-config", type=Path)
    replay_options.add_argument("--synthetic-only", action="store_true")
    parser.add_argument("--edf-worker", type=Path, help="Python with MNE for EDF input without a replay catalog")
    args = parser.parse_args()
    operator = None
    token = os.getenv("EEGAGENT_OPERATOR_TOKEN", "")
    if args.operator_project:
        from pydantic import TypeAdapter
        from .application import ApplicationService
        from .asset_tools import AssetConfig, AssetTools
        from .capture import CaptureConfig, CaptureService
        from .identity_tools import IdentityTools
        from .model_client import DeepSeekClient, DeepSeekConfig

        if not args.assets or len(token) < 24:
            parser.error("The clinical workbench requires --assets and EEGAGENT_OPERATOR_TOKEN.")
        assets = AssetTools(AssetConfig.load(args.assets))
        captures = CaptureService(CaptureConfig.load(args.capture_config), assets) if args.capture_config else None
        identities = IdentityTools(args.identity_config) if args.identity_config else None
        patient_registry = PatientRegistry.load(args.patient_bindings) if args.patient_bindings else None
        operator = ApplicationService(args.operator_db_dir, TypeAdapter(Identifier).validate_python(args.operator_project),
                                      DeepSeekClient(DeepSeekConfig.load(WEB.parents[1])), assets,
                                      identities=identities, memory_config=args.memory_config, captures=captures,
                                      patient_registry=patient_registry)
    replay_config = choose_replay_config(args.replay_config, args.synthetic_only)
    replay = open_replay(replay_config, args.db_dir/"replay", args.edf_worker) if not args.synthetic_only else None
    uvicorn.run(create_app(args.db_dir, operator=operator, operator_token=token, replay=replay),
                host="127.0.0.1", port=args.port)
