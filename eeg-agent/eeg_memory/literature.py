"""Bounded public literature search with a local receipt for each request."""

import json
import re
from urllib.error import URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from pydantic import Field

from .contracts import ContractModel, Identifier
from .delegation_store import encoded, timestamp
from .memory import RevisionConflict


TOPICS = {
    "eeg-artifacts": "EEG artifact rejection",
    "eeg-emotion": "EEG emotion recognition",
    "alzheimer-eeg": "EEG Alzheimer disease",
    "eeg-identity": "EEG biometric authentication",
}


class LiteratureRequest(ContractModel):
    operation: Identifier
    topic: Identifier
    limit: int = Field(default=3, ge=1, le=5)


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise URLError("Literature provider redirected the request.")


class Crossref:
    endpoint = "https://api.crossref.org/works"

    def search(self, query, limit):
        params = urlencode({"query.title": query, "rows": limit, "select": "DOI,title,published,container-title"})
        request = Request(self.endpoint + "?" + params, headers={"Accept": "application/json"})
        try:
            with build_opener(RejectRedirect()).open(request, timeout=10) as response:
                raw = response.read(256_001)
                if len(raw) > 256_000:
                    raise ValueError("Literature response exceeded its limit.")
                data = json.loads(raw)
        except URLError as exc:
            if hasattr(exc, "close"):
                exc.close()
            raise
        results = []
        for row in data["message"]["items"][:limit]:
            document = row.get("DOI", "")
            if not re.fullmatch(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]{1,180}", document):
                continue
            year = row.get("published", {}).get("date-parts", [[]])[0]
            results.append({"source_id": document, "title": (row.get("title") or [""])[0][:500],
                            "year": str(year[0]) if year else "", "journal": (row.get("container-title") or [""])[0][:160],
                            "url": "https://doi.org/" + quote(document, safe="/")})
        return results


class LiteratureStore:
    def __init__(self, connect, project, provider=None):
        self.connect, self.project = connect, project
        self.provider = provider or Crossref()
        with connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS literature_searches (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, operation TEXT NOT NULL,
                request TEXT NOT NULL, response TEXT NOT NULL, UNIQUE(project, operation))""")

    def search(self, request):
        query = TOPICS.get(request.topic)
        if query is None:
            raise ValueError("Select a public topic from the literature catalog.")
        payload = encoded(request.model_dump(mode="json"))
        with self.connect() as db:
            previous = self._operation(db, request.operation, payload)
        if previous is not None:
            return previous
        try:
            results = self.provider.search(query, request.limit)
            status = "found" if results else "no_results"
        except (OSError, AttributeError, IndexError, KeyError, TypeError, ValueError):
            results, status = [], "provider_unavailable"
        receipt = {"search_id": "search-" + uuid4().hex, "provider": "Crossref", "query": query,
                   "topic": request.topic, "searched_at": timestamp(), "status": status, "sources": results}
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO literature_searches VALUES (?,?,?,?,?)",
                       (receipt["search_id"], self.project, request.operation, payload, encoded(receipt)))
            return self._operation(db, request.operation, payload)

    def _operation(self, db, operation, payload):
        row = db.execute("SELECT request,response FROM literature_searches WHERE project=? AND operation=?",
                         (self.project, operation)).fetchone()
        if row is None:
            return None
        if row["request"] != payload:
            raise RevisionConflict("Operation already names another literature search.")
        return json.loads(row["response"])

    def get(self, search_id):
        with self.connect() as db:
            row = db.execute("SELECT response FROM literature_searches WHERE project=? AND id=?",
                             (self.project, search_id)).fetchone()
        if row is None:
            raise KeyError("Literature receipt was not found in this project.")
        return json.loads(row["response"])
