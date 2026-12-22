"""Validated policy configuration and transactional SQLite score recalculation."""
import math
from contextlib import closing

from flask import Blueprint, jsonify, request

from ..ahp_engine import recompute_base_scores, sync_scores
from ..db import get_db_connection, record_audit
from ..security import get_client_ip, get_current_user_id, zero_trust_pep

bp = Blueprint("policy", __name__)
AHP_PAIRS = {("role", "dept"), ("role", "history"), ("dept", "history")}


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_attribute_rules(data):
    if not isinstance(data, list):
        raise ValueError("属性策略必须为列表")
    rows = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("属性规则格式错误")
        attribute, value, score = item.get("attribute_type"), item.get("attribute_value"), item.get("score")
        if not isinstance(attribute, str) or not attribute.strip() or not isinstance(value, str) or not value.strip():
            raise ValueError("属性类型和属性值不能为空")
        if not is_number(score) or not 0 <= score <= 100:
            raise ValueError("属性分数必须为 0–100")
        pair = (attribute.strip(), value.strip())
        if pair in seen:
            raise ValueError("存在重复属性规则")
        seen.add(pair)
        rows.append((*pair, score))
    return rows


def parse_ahp_weights(data):
    if not isinstance(data, list):
        raise ValueError("权重矩阵必须为列表")
    rows = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("权重格式错误")
        pair = (item.get("factor_row"), item.get("factor_col"))
        weight = item.get("weight_value")
        if not all(isinstance(factor, str) for factor in pair) or pair not in AHP_PAIRS or pair in seen:
            raise ValueError("权重必须包含三组不同的成对比较")
        if not is_number(weight) or weight <= 0:
            raise ValueError("权重必须为有效正数")
        seen.add(pair)
        rows.append((*pair, weight))
    if seen != AHP_PAIRS:
        raise ValueError("权重必须包含三组不同的成对比较")
    return rows


@bp.route("/api/admin/config/attributes", methods=["GET", "POST"])
@zero_trust_pep(resource_level="admin_panel")
def manage_attribute_scores():
    if request.method == "GET":
        with closing(get_db_connection()) as conn:
            return jsonify([dict(row) for row in conn.execute(
                "SELECT id, attribute_type, attribute_value, score FROM attribute_scores_config"
            )])
    try:
        rows = parse_attribute_rules(request.get_json(silent=True))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    with closing(get_db_connection()) as conn, conn:
        conn.execute("DELETE FROM attribute_scores_config")
        conn.executemany(
            "INSERT INTO attribute_scores_config(attribute_type, attribute_value, score) VALUES (?, ?, ?)", rows
        )
        scores = recompute_base_scores(conn)
    sync_scores(scores)
    record_audit(get_current_user_id(), "策略变更", "管理员更改了信任分配制度", get_client_ip())
    return jsonify({"status": "success", "message": "属性评分策略已更新，并已重新评估系统内用户信任度"})


@bp.route("/api/admin/config/ahp", methods=["GET", "POST"])
@zero_trust_pep(resource_level="admin_panel")
def manage_ahp_matrix():
    if request.method == "GET":
        with closing(get_db_connection()) as conn:
            return jsonify([dict(row) for row in conn.execute(
                "SELECT factor_row, factor_col, weight_value FROM ahp_matrix_config"
            )])
    try:
        rows = parse_ahp_weights(request.get_json(silent=True))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    with closing(get_db_connection()) as conn, conn:
        conn.execute("DELETE FROM ahp_matrix_config")
        conn.executemany(
            "INSERT INTO ahp_matrix_config(factor_row, factor_col, weight_value) VALUES (?, ?, ?)", rows
        )
        scores = recompute_base_scores(conn)
    sync_scores(scores)
    record_audit(get_current_user_id(), "基准信任度调优", "管理员调整了基准信任度", get_client_ip())
    return jsonify({"status": "success", "message": "AHP权重矩阵已更新，已重新实时评估"})
