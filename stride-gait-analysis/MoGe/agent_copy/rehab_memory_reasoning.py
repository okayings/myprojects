"""Evidence retrieval and temporal reasoning over the actual rehabilitation store.

No embeddings or external services are required. Candidate scope/validity is a
hard gate; task-aware BM25 ranking and longitudinal calculations are inspectable.
"""
import collections
import json
import math
import re
import time

from rehab_memory import NEXT_DURATION_SOURCE, finite, identity, note_context_spans, session_state_predicate


ALIASES = {
    "fatigue": ("疲劳", "疲惫", "耐受", "累", "fatigue", "tired", "endurance"),
    "plan": ("方案", "计划", "目标", "处方", "plan", "target", "prescription"),
    "duration": ("时长", "分钟", "多久", "duration", "minutes"),
    "reference": ("参考", "评分", "基准", "reference", "score"),
    "assistance": ("扶持", "助行", "拐杖", "辅助", "辅助器具", "assistive", "support", "cane", "walker"),
    "pain": ("疼痛", "疼", "痛", "pain"),
    "balance": ("平衡", "不稳", "摇晃", "balance"),
}
INTENTS = {"auto", "current_plan", "observation", "preference", "fatigue_progress", "constraints"}
POLICIES = {"recency", "bm25", "task_aware", "task_aware_no_condition_match"}
CONDITION_KEYS = ("exercise_mode", "workload", "assistance", "question_policy", "pre_session_fatigue")
REWRITE_GENERIC_TERMS = {"记录", "观察", "患者", "病人", "情况", "训练", "医护", "是否", "可以", "需要",
    "近期", "最近", "结果", "数值", "patient", "record", "records", "note", "notes", "clinical",
    "observation", "training", "history", "what", "is", "the", "a", "of", "do", "does"}
HUMAN_ASSISTANCE_QUERY = re.compile(
    r"(?:搭把手|扶一把|有人扶(?:着)?|搀扶)(?:才行|才(?:能|可以)(?:走|步行)|走|步行|吗|么|[？?。；;！!]|$)")
HUMAN_ASSISTANCE_TERMS = ("扶持", "搀扶", "一人扶", "有人扶", "他人扶", "人工扶", "扶一把", "搭把手")
ENGLISH_GAIT_TERMS = re.compile(r"\b(?:walk(?:s|ed|ing)?|ambulat(?:e|es|ed|ing|ion)|gait|treadmill)\b", re.IGNORECASE)
ENGLISH_HUMAN_ASSISTANCE = re.compile(
    r"\b(?:(?:someone|another person|a caregiver|staff)\s+(?:to\s+)?"
    r"(?:hold(?:s|ing)?|held|support(?:s|ed|ing)?|assist(?:s|ed|ing)?)\s+(?:me|him|her|them|the patient)"
    r"|(?:hands-on|human|manual|staff|caregiver)\s+(?:assistance|support)"
    r"|(?:assistance|support)\s+(?:by|from)\s+(?:someone|another person|staff|a caregiver))\b", re.IGNORECASE)


def _english_human_assistance(text):
    return bool(ENGLISH_GAIT_TERMS.search(text) and ENGLISH_HUMAN_ASSISTANCE.search(text))


def _has_human_assistance_evidence(text):
    return any(term in text for term in HUMAN_ASSISTANCE_TERMS) or _english_human_assistance(text)


def tokenize(text):
    text = str(text).lower()
    result = re.findall(r"[a-z0-9_]+", text)
    for part in re.findall(r"[\u4e00-\u9fff]+", text):
        result.extend(part[i:i + 2] for i in range(max(0, len(part) - 1)))
    for canonical, variants in ALIASES.items():
        if any(word in text for word in variants):
            result.extend(["concept_" + canonical] * 2)
    return result


def infer_intent(query):
    lower = query.lower()
    if any(t in lower for t in ("比较", "变化", "趋势", "compare", "progress", "change")) and any(t in lower for t in ALIASES["fatigue"]):
        return "fatigue_progress"
    if any(t in lower for t in ("限制", "禁忌", "注意", "助行", "constraint", "restriction", "cane", "walker")):
        return "constraints"
    if any(t in lower for t in ("偏好", "语气", "鼓励", "preference", "style")):
        return "preference"
    if any(t in lower for t in ("目标", "方案", "参考", "计划", "plan", "target", "reference")):
        return "current_plan"
    duration_query = any(t in lower for t in (*ALIASES["duration"], "how long"))
    training_query = any(t in lower for t in ("训练", "练习", "每次练", "training", "session"))
    # A duration request about training is a plan lookup, unless it asks about fatigue.
    # The task filter otherwise discards the very clinician_plan evidence it needs.
    if duration_query and training_query and not any(t in lower for t in ALIASES["fatigue"]):
        return "current_plan"
    return "observation"


def fatigue_measurement(state):
    """Rest is not silently converted into a positive fatigue report."""
    points = [p for p in state.get("fatigue_points", []) if p.get("kind") == "mild_fatigue"]
    first = points[0] if points and finite(points[0].get("source_seconds")) and finite(points[0].get("active_elapsed_seconds")) else None
    elapsed = state.get("active_elapsed_seconds")
    clock = bool(state.get("clock_available", False))
    return {"metric": "time_to_first_reported_fatigue",
            "first_seconds": first.get("active_elapsed_seconds") if first else None,
            "response_origin": first.get("response_origin", "unknown") if first else None,
            "last_not_tired_seconds": first.get("last_not_tired_active_seconds") if first else None,
            "observation_seconds": elapsed if finite(elapsed) else None,
            "right_censored": not points and clock and finite(elapsed) and elapsed > 0,
            "timing_unknown": bool(points and first is None), "clock_available": clock}


def compare_fatigue(first, second):
    """Compare recorded, matched conditions; never claim treatment causality."""
    earlier, later = sorted((first, second), key=lambda d: (d["created"], d["id"]))
    conditions = [d.get("conditions") or {} for d in (earlier, later)]
    missing = [key for key in CONDITION_KEYS if any(c.get(key) in (None, "", "unknown") for c in conditions)]
    changed = [key for key in CONDITION_KEYS if key not in missing and conditions[0][key] != conditions[1][key]]
    metrics = [d["measurement"] for d in (earlier, later)]
    reasons = []
    if missing: reasons.append("missing_comparison_conditions:" + ",".join(missing))
    if changed: reasons.append("different_comparison_conditions:" + ",".join(changed))
    if any(c.get("pre_session_fatigue") not in (None, "", "unknown", "not_tired") for c in conditions):
        reasons.append("preexisting_fatigue_prevents_onset_comparison")
    if any(not m["clock_available"] or m["timing_unknown"] for m in metrics): reasons.append("fatigue_timing_unavailable")
    if any(m["right_censored"] for m in metrics): reasons.append("no_fatigue_observed_is_a_lower_bound")
    if any(m["first_seconds"] is None for m in metrics):
        reasons.append("first_reported_fatigue_missing")
    else:
        origins = [m["response_origin"] for m in metrics]
        if any(origin not in ("prompted", "spontaneous") for origin in origins):
            reasons.append("response_origin_unknown")
        elif origins[0] != origins[1]:
            reasons.append("different_response_origins")
    result = {"answerable": not reasons, "reasons": reasons, "evidence_ids": [earlier["id"], later["id"]],
              "measurements": metrics, "claim": "observational_self_report_not_causal_recovery_proof"}
    if not reasons:
        before, after = [m["first_seconds"] for m in metrics]
        result.update(change_seconds=round(after - before, 6),
                      relative_change_percent=round(100 * (after - before) / before, 4) if before > 0 else None)
    return result


class MemoryReasoner:
    def __init__(self, memory):
        self.memory = memory

    def _facts(self, patient, as_of):
        rows = self.memory.db.execute("""SELECT m.*, (
            SELECT status FROM memory_lifecycle l
            WHERE l.patient=m.patient AND l.memory_id=m.id AND l.at<=?
            ORDER BY l.at DESC,l.seq DESC LIMIT 1) AS effective_status
            FROM memories m WHERE m.patient=? AND m.created<=? AND m.expires>?""",
            (as_of, patient, as_of, as_of)).fetchall()
        result = []
        for row in rows:
            if row["effective_status"] != "approved" or row["source"] == NEXT_DURATION_SOURCE:
                continue
            payload = json.loads(row["payload"])
            text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            result.append({"id": "fact:" + row["id"], "kind": row["kind"], "key": row["key"],
                           "text": text, "created": row["created"], "session": row["session"],
                           "payload": payload, "source": row["source"], "authority": "clinician_approved"})
        return result

    def _notes(self, patient, as_of):
        rows = self.memory.db.execute("SELECT note_id,raw,created,session FROM clinician_notes WHERE patient=? AND created<=? ORDER BY created,note_id",
                                      (patient, as_of)).fetchall()
        result = []
        for row in rows:
            text = row["raw"]
            for start in range(0, len(text), 350):
                result.append({"id": f"note:{row['note_id']}:{start}", "kind": "observation", "key": row["note_id"],
                    "text": text[start:start + 400], "raw_note": text, "window_start": start,
                    "created": row["created"], "session": row["session"],
                    "source": "clinician_entered", "authority": "quoted_observation_not_current_order"})
        return result

    def _sessions(self, patient, as_of):
        rows = self.memory.db.execute(f"""SELECT s.*, (
            SELECT payload FROM training_events e WHERE e.patient=s.patient AND e.session=s.session
            AND {session_state_predicate('e.')} AND e.created<=?
            ORDER BY e.created DESC,e.rowid DESC LIMIT 1) AS historical_payload
            FROM training_sessions s WHERE s.patient=? AND s.created<=? ORDER BY s.created,s.session""",
            (as_of, patient, as_of)).fetchall()
        result = []
        for row in rows:
            # A historical query must not use the session's later final state.
            if row["historical_payload"] is not None:
                state = json.loads(row["historical_payload"]).get("state", {})
            elif row["updated"] <= as_of:
                state = json.loads(row["state"])
            else:
                continue
            metric = fatigue_measurement(state)
            conditions = state.get("config", {}).get("comparison_context") or state.get("comparison_context") or {}
            content = {"fatigue": metric, "conditions": conditions, "status": state.get("status"),
                       "duration_seconds": state.get("target_duration_seconds")}
            result.append({"id": "session:" + row["session"], "kind": "session", "key": row["session"],
                "text": json.dumps(content, ensure_ascii=False, sort_keys=True), "created": row["created"],
                "session": row["session"], "measurement": metric, "conditions": conditions,
                "source": "source_clock_and_patient_report", "authority": "observational"})
        return result

    def search(self, patient, session, query, intent="auto", as_of=None, budget_chars=4000,
               query_variants=None):
        """Recover empty text retrieval with at most two alternate queries.

        Explicit colloquial human-assistance questions require evidence on that
        topic. Intent, patient scope, date and validity gates stay fixed.
        """
        started = time.perf_counter()
        variants = [] if query_variants is None else query_variants
        if not isinstance(variants, list) or len(variants) > 2 or any(
                not isinstance(v, str) or not v.strip() or len(v) > 160 for v in variants):
            raise ValueError("Provide at most two nonempty query variants of at most 160 characters")
        resolved = infer_intent(query) if intent == "auto" and isinstance(query, str) else intent
        text_search = resolved in ("observation", "constraints")
        human_assistance = text_search and isinstance(query, str) and (
            bool(HUMAN_ASSISTANCE_QUERY.search(query)) or _english_human_assistance(query))
        primary = self.retrieve(patient, session, query, intent=resolved, as_of=as_of, budget_chars=budget_chars,
                                require_human_assistance=human_assistance)
        result, attempts, effective = primary, [], query
        # Freeze the evidence time even if a new record arrives between attempts.
        if text_search and not primary["evidence"] and not primary["note_context_omissions"]:
            alternatives = [variant for variant in dict.fromkeys(value.strip() for value in variants) if variant != query]
            if human_assistance:
                # Keep one slot for the trusted vocabulary if a supplied query
                # is off-topic or too specific to retrieve a relevant note.
                canonical = " ".join(HUMAN_ASSISTANCE_TERMS)
                alternatives = [variant for variant in alternatives if _has_human_assistance_evidence(variant)]
                alternatives = [variant for variant in alternatives if variant != canonical][:1] + [canonical]
            for variant in alternatives:
                retried = self.retrieve(patient, session, variant, intent=resolved,
                                        as_of=primary["as_of"], budget_chars=budget_chars,
                                        require_human_assistance=human_assistance)
                anchors = set(tokenize(variant)) - REWRITE_GENERIC_TERMS
                supported = [item for item in retried["evidence"] if anchors.intersection(
                    tokenize(item["text"] + " " + item["key"]))]
                attempts.append({"query": variant, "retrieved_evidence_ids": retried["evidence_ids"],
                    "evidence_ids": [x["id"] for x in supported], "answerable": bool(supported),
                    "reason": "topic_overlap" if supported else "no_topic_overlap"})
                if supported:
                    result = {**retried, "evidence": supported, "evidence_ids": [x["id"] for x in supported],
                              "answerable": True, "abstention_reason": None,
                              "context_chars": len(json.dumps(supported, ensure_ascii=False))}
                    effective = variant
                    break
                if human_assistance and not retried["evidence"] and retried["note_context_omissions"]:
                    result = retried
        result["query_resolution"] = {"original_query": query, "effective_query": effective,
            "variants_provided": len(variants), "attempts": attempts, "used_rewrite": effective != query,
            "interpretation": "rewritten_retrieval_still_requires_original_question_grounding"}
        if human_assistance:
            result["query_resolution"]["required_evidence_topic"] = "human_assistance"
        self.memory.audit(patient, session, "memory_search_resolved", result["query_resolution"])
        result["search_latency_ms"] = round(1000 * (time.perf_counter() - started), 3)
        return result

    @staticmethod
    def _bm25(docs, query):
        terms = tokenize(query)
        bags = [collections.Counter(tokenize(d["text"] + " " + d.get("key", ""))) for d in docs]
        lengths = [sum(b.values()) for b in bags]
        average = sum(lengths) / max(1, len(lengths)) or 1
        scores = [0.0] * len(docs)
        for term in set(terms):
            count = sum(term in b for b in bags)
            if not count:
                continue
            idf = math.log(1 + (len(docs) - count + .5) / (count + .5))
            for index, bag in enumerate(bags):
                frequency = bag[term]
                scores[index] += idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * lengths[index] / average))
        return scores

    def retrieve(self, patient, session, query, intent="auto", as_of=None, budget_chars=6500,
                 top_k=4, policy="task_aware", *, require_human_assistance=False):
        started = time.perf_counter()
        patient, session = identity(patient), identity(session)
        if intent not in INTENTS or policy not in POLICIES:
            raise ValueError("Unsupported memory intent or retrieval policy")
        if not isinstance(query, str) or len(query) > 800:
            raise ValueError("Query must be a string of at most 800 characters")
        now = self.memory.clock()
        at = now if as_of is None else as_of
        if not finite(at) or at > now:
            raise ValueError("Cannot retrieve future evidence")
        budget_chars = max(300, min(12000, int(budget_chars)))
        top_k = max(1, min(12, int(top_k)))
        intent = infer_intent(query) if intent == "auto" else intent
        docs = self._facts(patient, at) + self._notes(patient, at) + self._sessions(patient, at)
        scores = self._bm25(docs, query)
        for doc, score in zip(docs, scores):
            doc["lexical_score"] = score
        relevant_kinds = {"current_plan": {"clinician_plan"}, "preference": {"preference"},
                          "fatigue_progress": {"session"}, "constraints": {"clinician_plan", "observation"},
                          "observation": {"observation", "episode"}}[intent]
        if policy == "recency":
            # Match the old read path: latest three sessions/notes plus valid fact types.
            allowed_sessions = {d["id"] for d in sorted((d for d in docs if d["kind"] == "session"), key=lambda d:d["created"], reverse=True)[:3]}
            recent_notes = {d["key"] for d in sorted((d for d in docs if d["kind"] == "observation"), key=lambda d:d["created"], reverse=True)[:3]}
            docs = [d for d in docs if d["kind"] not in ("session", "observation") or d["id"] in allowed_sessions or d["key"] in recent_notes]
            ranked = sorted(docs, key=lambda d:(d["kind"] in relevant_kinds, d["created"], d["id"]), reverse=True)
        elif policy == "bm25":
            ranked = sorted(docs, key=lambda d:(d["lexical_score"], d["created"], d["id"]), reverse=True)
        else:
            def rank(doc):
                type_bonus = 4.0 if doc["kind"] in relevant_kinds else 0.0
                if intent == "constraints" and any(t in doc["text"].lower() + doc["key"].lower() for t in ("assist", "扶", "助行", "禁止", "限制", "禁忌")):
                    type_bonus += 3
                return (doc["lexical_score"] + type_bonus, doc["created"], doc["id"])
            ranked = sorted(docs, key=rank, reverse=True)
        comparison = None
        if intent == "fatigue_progress":
            sessions = sorted((d for d in ranked if d["kind"] == "session"), key=lambda d:(d["created"],d["id"]), reverse=True)
            pair = sessions[:2]
            if policy == "task_aware" and len(sessions) > 1:
                latest = sessions[0]
                matched = next((d for d in sessions[1:] if all(latest["conditions"].get(k) not in (None,"","unknown")
                    and latest["conditions"].get(k) == d["conditions"].get(k) for k in CONDITION_KEYS)), None)
                pair = [latest, matched] if matched else pair
            if len(pair) == 2:
                comparison = compare_fatigue(*pair)
                ids = {d["id"] for d in pair}
                ranked = pair + [d for d in ranked if d["id"] not in ids]
        selected, context_chars = [], 2  # Outer JSON list brackets.
        note_spans, delivered_spans, omitted_spans = {}, set(), set()
        for doc in ranked:
            if policy.startswith("task_aware") and doc["kind"] not in relevant_kinds:
                continue
            # Do not force a text answer when no query term has any evidence.
            if intent in ("observation", "constraints") and doc["lexical_score"] <= 0:
                continue
            if intent == "current_plan" and policy.startswith("task_aware") and not (
                    doc["key"] in ("training_goal", "goal", "plan", "training_plan", "reference", "duration") or
                    any(k in doc.get("payload", {}) for k in ("target_duration_seconds", "target_stance_seconds", "reference_seconds"))):
                continue
            item = {k: doc[k] for k in ("id", "kind", "key", "text", "created", "session", "source", "authority")}
            item["retrieval_score"] = round(doc["lexical_score"], 6)
            span_key = None
            if doc["kind"] == "observation":
                note_key = (doc["session"], doc["key"])
                if note_key not in note_spans:
                    note_spans[note_key] = note_context_spans(doc["raw_note"])
                start = doc["window_start"]
                end = start + len(doc["text"])
                spans = [(a, b) for a, b in note_spans[note_key] if a < end and b > start]
                if not spans:
                    continue
                start, end = spans[0][0], spans[-1][1]
                span_key = (*note_key, start, end)
                if span_key in delivered_spans or span_key in omitted_spans:
                    continue
                item["text"] = doc["raw_note"][start:end]
                item["source_span"] = [start, end]
            if require_human_assistance and not _has_human_assistance_evidence(item["text"]):
                continue
            item_chars = len(json.dumps(item, ensure_ascii=False))
            if span_key is not None and item_chars + 2 > budget_chars:
                omitted_spans.add(span_key)
                continue
            next_chars = context_chars + item_chars + (2 if selected else 0)
            if next_chars > budget_chars:
                continue
            selected.append(item)
            context_chars = next_chars
            if span_key is not None:
                delivered_spans.add(span_key)
            if len(selected) >= top_k:
                break
        if comparison and not set(comparison["evidence_ids"]).issubset({d["id"] for d in selected}):
            comparison = {"answerable": False, "reasons": ["evidence_exceeded_context_budget"], "evidence_ids": []}
        answerable = bool(selected)
        if intent == "fatigue_progress":
            answerable = bool(comparison and comparison["answerable"])
        elif intent in ("current_plan", "preference"):
            answerable = bool(selected and selected[0]["kind"] in relevant_kinds)
        abstention_reason = None
        if not answerable:
            abstention_reason = ("note_context_exceeds_budget" if not selected and omitted_spans
                                 else "insufficient_relevant_or_comparable_evidence")
        result = {"intent": intent, "policy": policy, "as_of": at, "evidence": selected,
                  "evidence_ids": [d["id"] for d in selected], "answerable": answerable,
                  "abstention_reason": abstention_reason, "note_context_omissions": len(omitted_spans),
                  "comparison": comparison, "context_chars": context_chars,
                  "candidate_count": len(docs), "latency_ms": round(1000 * (time.perf_counter() - started), 3)}
        self.memory.audit(patient, session, "memory_retrieval", {k: result[k] for k in
            ("intent", "policy", "as_of", "evidence_ids", "answerable", "abstention_reason", "note_context_omissions",
             "context_chars", "candidate_count", "latency_ms")})
        return result
