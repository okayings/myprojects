"""UEBA: train Isolation Forest on recent identity-level audit features."""
import argparse
import logging
import os
import sqlite3
import time
from contextlib import closing

import joblib
import pandas as pd
from redis.exceptions import RedisError, WatchError
from sklearn.ensemble import IsolationForest

from backend.config import load_settings
from backend.db import get_db_connection
from backend.infrastructure import make_redis

logger = logging.getLogger(__name__)
FEATURE_COLUMNS = ["total_requests", "avg_risk", "max_risk", "unique_actions"]
MIN_ENTITIES = 5
MIN_ENFORCEMENT_RISK = 3.5
CONFIRMATION_CYCLES = 2
RISK_MAPPING = {
    "身份认证": 1, "ABAC 策略放行": 1, "策略放行": 1, "提权成功": 1, "认证成功": 1,
    "账号注册": 2, "认证失败": 5, "设备风险": 5, "当前设备存在风险": 5,
    "环境突变": 6, "网络环境变化": 6, "策略阻断": 7, "阶梯认证": 7,
    "ABAC 越权拦截": 8, "越权拦截": 8, "ABAC 环境拦截": 8, "ABAC拦截": 8,
    "触发熔断": 9, "触发滑动窗口熔断": 9, "高频攻击聚合": 9, "熔断": 9,
    "安全警告": 10,
}


def fetch_audit_logs(settings):
    # Only real identities can be downgraded. Exclude analyzer-generated events
    # to avoid treating the model's own decisions as fresh evidence.
    with closing(get_db_connection(settings.db_path)) as conn:
        return pd.read_sql_query(
            """SELECT a.id, a.user_id, a.action, a.timestamp FROM audit_logs AS a
               JOIN users AS u ON u.id = a.user_id
               WHERE a.timestamp >= datetime('now', '-1 day', 'localtime')
                 AND a.action <> 'AI 智能熔断'""",
            conn,
        )


def build_features(events, groups=("user_id",)):
    if events.empty:
        return pd.DataFrame(columns=[*groups, *FEATURE_COLUMNS])
    frame = events.copy()
    frame = frame[frame["action"] != "AI 智能熔断"].copy()
    frame["risk_score"] = frame["action"].map(RISK_MAPPING).fillna(3)
    return frame.groupby(list(groups)).agg(
        total_requests=("id", "count"),
        avg_risk=("risk_score", "mean"),
        max_risk=("risk_score", "max"),
        unique_actions=("action", "nunique"),
    ).reset_index()


def train_model(features):
    model = IsolationForest(n_estimators=100, contamination=0.1, random_state=42)
    model.fit(features[FEATURE_COLUMNS])
    return model


def predict(model, features):
    result = features.copy()
    result["anomaly_label"] = model.predict(result[FEATURE_COLUMNS])
    result["anomaly_score"] = model.decision_function(result[FEATURE_COLUMNS])
    return result


def enforcement_candidates(result):
    """Require corroborating audit risk before an anomaly can downgrade trust."""
    return result[
        (result["anomaly_label"] == -1)
        & (result["avg_risk"] >= MIN_ENFORCEMENT_RISK)
        & (result["max_risk"] >= 5)
    ]


def save_model(model, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        joblib.dump(model, temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def apply_decisions(result, settings, cache):
    changed = 0
    for row in result.itertuples(index=False):
        if row.anomaly_label != -1:
            continue
        score_key = f"s_behavior_{row.user_id}"
        revoke_key = f"jwt_revoke_{row.user_id}"
        # Compare and set within one optimistic transaction so repeated cycles
        # cannot independently downgrade the same already-low score.
        for _ in range(3):
            try:
                with cache.pipeline() as pipe:
                    pipe.watch(score_key)
                    if float(pipe.get(score_key) or 100) <= 30:
                        break
                    pipe.multi()
                    pipe.set(score_key, 10)
                    pipe.set(revoke_key, time.time())
                    pipe.execute()
                with closing(get_db_connection(settings.db_path)) as conn, conn:
                    conn.execute(
                        """INSERT INTO audit_logs (user_id, action, detail, ip_address)
                           VALUES (?, ?, ?, ?)""",
                        (row.user_id, "AI 智能熔断",
                         f"引擎检测到行为轨迹异常 (离群指数: {row.anomaly_score:.2f})，触发自动降权",
                         "UEBA_Engine_Node"),
                    )
                changed += 1
                break
            except WatchError:
                continue
        else:
            logger.warning("Risk score was changed concurrently; retrying on a subsequent cycle")
    return changed


def run_ueba_analysis(settings=None, cache=None, cycles=None, interval=15, retrain_interval=60, enforce=False):
    settings = settings or load_settings()
    cache = cache if cache is not None else make_redis(settings)
    last_train = None
    model = None
    runs = []
    confirmations = {}
    iteration = 0
    while cycles is None or iteration < cycles:
        iteration += 1
        report = {
            "cycle": iteration, "entities": 0, "retrained": False,
            "flagged": 0, "risk_candidates": 0, "confirmed": 0, "downgraded": 0,
        }
        try:
            features = build_features(fetch_audit_logs(settings))
            report["entities"] = len(features)
            if len(features) < MIN_ENTITIES or features["total_requests"].sum() < 10:
                report["status"] = "insufficient_data"
                confirmations.clear()
            else:
                now = time.monotonic()
                if model is None or now - last_train >= retrain_interval:
                    trained = train_model(features)
                    save_model(trained, settings.model_path)
                    model = trained
                    last_train = now
                    report["retrained"] = True
                result = predict(model, features)
                anomalies = result[result["anomaly_label"] == -1]
                report["status"] = "analyzed"
                report["flagged"] = len(anomalies)
                candidates = enforcement_candidates(result)
                confirmations = {
                    uid: confirmations.get(uid, 0) + 1 for uid in candidates["user_id"]
                }
                confirmed = candidates[
                    candidates["user_id"].map(confirmations) >= CONFIRMATION_CYCLES
                ]
                report["risk_candidates"] = len(candidates)
                report["confirmed"] = len(confirmed)
                report["alerts"] = [
                    {
                        "user_id": row.user_id,
                        "anomaly_score": round(float(row.anomaly_score), 4),
                        "avg_risk": round(float(row.avg_risk), 2),
                        "confirmation_cycles": confirmations.get(row.user_id, 0),
                    }
                    for row in anomalies.itertuples(index=False)
                ]
                if enforce:
                    report["downgraded"] = apply_decisions(confirmed, settings, cache)
        except (sqlite3.Error, RedisError, OSError, ValueError) as error:
            confirmations.clear()
            report["status"] = "error"
            report["error"] = type(error).__name__
            logger.warning("UEBA cycle failed; retrying the next cycle: %s", type(error).__name__)
        print(report, flush=True)
        if cycles is not None:
            runs.append(report)
        if cycles is None or iteration < cycles:
            time.sleep(interval)
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, help="有限轮次，适用于可复现验证")
    parser.add_argument("--interval", type=float, default=15)
    parser.add_argument("--retrain-interval", type=float, default=60)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enforce", action="store_true", help="启用经过风险证据及连续扫描确认的自动降权")
    mode.add_argument("--observe-only", action="store_true", help="仅分析（默认）")
    args = parser.parse_args()
    if (args.cycles is not None and args.cycles < 1) or args.interval < 0 or args.retrain_interval <= 0:
        parser.error("轮次与重训间隔必须为正数，扫描间隔不得为负")
    try:
        results = run_ueba_analysis(cycles=args.cycles, interval=args.interval,
                                    retrain_interval=args.retrain_interval, enforce=args.enforce)
        return 1 if any(result["status"] == "error" for result in results) else 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
