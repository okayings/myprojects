"""Versioned research reports derived from registered analysis evidence."""

from html import escape
import json
import re
from uuid import uuid4

from pydantic import Field

from .contracts import ContractModel, Identifier
from .delegation_store import encoded, fingerprint, timestamp
from .memory import RevisionConflict


class ReportRequest(ContractModel):
    operation: Identifier
    literature_ids: tuple[Identifier, ...] = Field(default=(), max_length=3, strict=False)


class ReportReview(ContractModel):
    operation: Identifier
    approved: bool


class ReportStore:
    def __init__(self, connect, project, clinician, patient_registration_matches, memory_status):
        self.connect, self.project, self.clinician = connect, project, clinician
        self.patient_registration_matches = patient_registration_matches
        self.memory_status = memory_status
        with connect() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS analysis_reports (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, run_id TEXT NOT NULL, version INTEGER NOT NULL,
                record TEXT NOT NULL, context_revision INTEGER, digest TEXT NOT NULL, content TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE(project,run_id,version));
                CREATE TABLE IF NOT EXISTS report_operations (
                project TEXT NOT NULL, operation TEXT NOT NULL, request TEXT NOT NULL,
                report_id TEXT NOT NULL REFERENCES analysis_reports(id), PRIMARY KEY(project,operation));
                CREATE TABLE IF NOT EXISTS report_reviews (
                report_id TEXT PRIMARY KEY REFERENCES analysis_reports(id), operation TEXT NOT NULL,
                approved INTEGER NOT NULL, actor TEXT NOT NULL, reviewed_at TEXT NOT NULL);""")

    def _row(self, db, report_id):
        row = db.execute("SELECT * FROM analysis_reports WHERE project=? AND id=?", (self.project, report_id)).fetchone()
        if row is None:
            raise KeyError("Report was not found in this project.")
        return row

    def _public(self, db, row):
        review = db.execute("SELECT * FROM report_reviews WHERE report_id=?", (row["id"],)).fetchone()
        latest = db.execute("SELECT MAX(version) FROM analysis_reports WHERE project=? AND run_id=?",
                            (self.project, row["run_id"])).fetchone()[0]
        context = row["context_revision"]
        changed = context is not None and context != self.clinician._head(db, row["record"])["revision"]
        content = json.loads(row["content"])
        identity = content.get("patient_workflow")
        if identity and not self.patient_registration_matches(identity["workflow_id"]):
            changed = True
        if not changed and self.memory_status(row["run_id"])["state"] == "review_required":
            changed = True
        status = "draft" if review is None else "reviewed" if review["approved"] else "declined"
        decision = {**dict(review), "approved": bool(review["approved"])} if review else None
        return {"report_id": row["id"], "run_id": row["run_id"], "version": row["version"],
                "context_revision": context, "status": "superseded" if changed or latest != row["version"] else status,
                "created_at": row["created_at"], "content_sha256": row["digest"], "review": decision,
                "content": content}

    def existing(self, db, run_id, request):
        payload = encoded([run_id, request.model_dump(mode="json")])
        row = db.execute("SELECT request,report_id FROM report_operations WHERE project=? AND operation=?",
                         (self.project, request.operation)).fetchone()
        if row is None:
            return None
        if row["request"] != payload:
            raise RevisionConflict("Operation already names a different report request.")
        return self._public(db, self._row(db, row["report_id"]))

    def create(self, run_id, request, content):
        digest = fingerprint(content)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = self.existing(db, run_id, request)
            if previous is not None:
                return previous
            context, record = content["context_revision"], content["record"]
            if context is not None and context != self.clinician._head(db, record)["revision"]:
                raise RevisionConflict("Context changed before the report could be saved.")
            if self.memory_status(run_id)["state"] == "review_required":
                raise RevisionConflict("Recalled memory changed before the report could be saved.")
            row = db.execute("SELECT * FROM analysis_reports WHERE project=? AND run_id=? ORDER BY version DESC LIMIT 1",
                             (self.project, run_id)).fetchone()
            if row is None or row["digest"] != digest:
                version = row["version"] + 1 if row else 1
                report_id = "report-" + uuid4().hex
                db.execute("INSERT INTO analysis_reports VALUES (?,?,?,?,?,?,?,?,?)",
                           (report_id, self.project, run_id, version, record, context, digest, encoded(content), timestamp()))
                row = self._row(db, report_id)
            db.execute("INSERT INTO report_operations VALUES (?,?,?,?)",
                       (self.project, request.operation, encoded([run_id, request.model_dump(mode="json")]), row["id"]))
            result = self._public(db, row)
            db.commit()
        return result

    def get(self, report_id):
        with self.connect() as db:
            db.execute("BEGIN")
            return self._public(db, self._row(db, report_id))

    def review(self, report_id, request, actor):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, report_id)
            public = self._public(db, row)
            existing = public["review"]
            if existing and (existing["operation"], bool(existing["approved"]), existing["actor"]) == (
                request.operation, request.approved, actor,
            ):
                return public
            if public["status"] != "draft":
                raise RevisionConflict("Only a current draft can be reviewed.")
            db.execute("INSERT INTO report_reviews VALUES (?,?,?,?,?)",
                       (report_id, request.operation, request.approved, actor, timestamp()))
            result = self._public(db, row)
            db.commit()
        return result


def report_html(report):
    content = report["content"]
    evidence = content["evidence"]
    labels = {"draft": "待复核", "reviewed": "已复核", "declined": "已驳回", "superseded": "已失效"}
    rows = []
    for item in evidence.get("measurements", []):
        measurements = "".join(f"<tr><td>{escape(channel)}</td><td>{value:.4f}</td></tr>"
                               for channel, value in item["rms_uv"].items())
        rows.append(f"<p>证据 {escape(item['evidence_id'])} · {item['window']['start_s']:g}–{item['window']['end_s']:g} 秒</p>"
                    f"<table><thead><tr><th>通道</th><th>RMS (µV)</th></tr></thead><tbody>{measurements}</tbody></table>")
    for item in evidence.get("recording_checks", []):
        rows.append(f"<p>元数据检查 · {len(item['channels'])} 通道 · {item['sampling_hz']:g} Hz · {item['duration_s']:g} 秒"
                    f" · 证据 {escape(item['evidence_id'])}</p>")
    for item in evidence.get("predictions", []):
        rows.append(f"<p>固定模型输出 · 中性 {item['neutral_probability']:.2%} · 积极 {item['positive_probability']:.2%}"
                    f" · 产物 {escape(item['artifact_id'])}</p>")
    for item in evidence.get("verifications", []):
        rows.append(f"<p>核验 {escape(item['decision'])} · 产物 {escape(item['artifact_id'])}</p>")
    observation = content.get("observation")
    note = escape(observation["note"]) if observation else "该上下文版本无状态说明。"
    sources = []
    for search in content["literature"]:
        for source in search["sources"]:
            url = source["url"]
            if re.fullmatch(r"https://doi\.org/10\.\d{4,9}/[-._/%A-Za-z0-9]{1,550}", url):
                sources.append(f'<li><a href="{escape(url)}">{escape(source["title"])}</a> · {escape(source["source_id"])}</li>')
    identity = "已执行" if evidence.get("verifications") else "本次任务未执行"
    review = report["review"]
    reviewed = f" · {escape(review['actor'])} · {escape(review['reviewed_at'])}" if review else ""
    capture = content.get("capture_source")
    source_label = {"edf_replay": "EDF 回放", "lsl_stream": "LSL 采集"}
    variant = {"synthetic": "合成测试流", "hardware": "登记设备流"}
    stream_kind = f" · {variant[capture['input_kind']]}" if capture and capture.get("input_kind") in variant else ""
    replay = f"<p>{source_label[capture['origin']]}{stream_kind} · 封存版本 {escape(capture['version'])}</p>" if capture else ""
    paired = content.get("patient_workflow")
    registration = (f"<p>{'合成登记测试' if paired['provenance'] == 'synthetic_fixture' else '研究登记'} "
                    f"{escape(paired['registration_ref'])} · 身份运行 {escape(paired['identity_run_id'])}</p>"
                    if paired else "")
    dependencies = content.get("memory_dependencies", [])
    memory = ("<h2>记忆来源</h2><ul>" + "".join(f"<li>{escape(item['memory_id'])}</li>" for item in dependencies) + "</ul>"
              if dependencies else "")
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>EEGAgent 研究报告</title><style>body{{max-width:800px;margin:36px auto;padding:0 20px;font:16px/1.6 system-ui;color:#16332d}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:5px 14px;border-bottom:1px solid #dce8e4;text-align:left}}
p{{overflow-wrap:anywhere}}.meta{{background:#eef5f2;padding:12px}}</style></head><body><main>
<h1>EEGAgent 研究报告</h1><p class="meta">版本 {report['version']} · {labels[report['status']]}{reviewed}</p>
<p>记录 {escape(content['record'])} · 运行 {escape(report['run_id'])} · 生成于 {escape(report['created_at'])}</p>{replay}{registration}
<h2>结论与工具证据</h2><p>{escape(content['conclusion'])}</p>{''.join(rows)}<p>EEG 身份核验 · {identity}</p>
<h2>状态说明</h2><p>{note}</p>{memory}<h2>背景文献</h2>{'<ul>'+''.join(sources)+'</ul>' if sources else '<p>无选入文献。</p>'}
</main></body></html>'''
