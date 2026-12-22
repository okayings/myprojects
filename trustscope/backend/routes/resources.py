"""User status, signed device reports and protected resources."""
import hashlib
import hmac
import json
import math
import time

from flask import Blueprint, current_app, jsonify, request
from ..db import get_db_connection, record_audit
from ..infrastructure import redis_client
from ..security import api_rate_limit, get_client_ip, get_current_user_id, zero_trust_pep
from ..trust import get_trust_score

bp = Blueprint("resources", __name__)

@bp.route('/')
@bp.route('/api/user_status', methods=['GET'])
def get_user_status():
    user_id = get_current_user_id()
    if not user_id: return jsonify({"error": "缺少合法的JWT令牌"}), 401
    score, s_b, s_n, s_d = get_trust_score(user_id)
    current_ip = get_client_ip()
    conn = get_db_connection()
    # 多查询一个 mfa_secret 字段
    user_data = conn.execute('SELECT role, department, mfa_secret FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    # 安全剥离密钥，只生成True/False 状态
    user_dict = dict(user_data) if user_data else {}
    mfa_bound = bool(user_dict.pop('mfa_secret', ''))

    # 探针失联，强行清空设备数据
    last_beat = redis_client.get(f"last_device_beat_{user_id}")
    if not last_beat or (time.time() - float(last_beat) > 15):
        device_info = {}
    else:
        device_raw = redis_client.get(f"device_{user_id}")
        device_info = json.loads(device_raw) if device_raw else {}

    return jsonify({
        "status": "success", "user_id": user_id, "score": score,
        "sub_scores": {"behavior": s_b, "network": s_n, "device": s_d},
        "attributes": user_dict,
        "device_info": device_info,
        "current_ip": current_ip,
        "mfa_bound": mfa_bound
    })

@bp.route('/api/report_status', methods=['POST'])
def report_status():
    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    user_id = data.get("user_id")
    device_info = data.get("device_info", {})

    if not isinstance(user_id, str) or not user_id or not isinstance(device_info, dict):
        return jsonify({"error": "缺少数据"}), 400
    client_ts = request.headers.get("X-Agent-Timestamp")
    client_sig = request.headers.get("X-Agent-Signature")

    # 拦截完全没有签名的非法伪造请求
    if not client_ts or not client_sig:
        record_audit(user_id, "安全警告", "拦截到无签名的非法探针伪造请求", get_client_ip())
        return jsonify({"error": "Missing Security Signature"}), 403

    # 抗重放攻击校验
    try:
        timestamp = float(client_ts)
    except ValueError:
        return jsonify({"error": "Invalid Timestamp"}), 400
    if not math.isfinite(timestamp) or abs(time.time() - timestamp) > 60:
        record_audit(user_id, "安全警告", "探针疑似失联", get_client_ip())
        return jsonify({"error": "Timestamp Expired (Replay Attack Detected)"}), 403

    # 防伪造验签
    fw_status = device_info.get("firewall", "OFF")
    disk_status = device_info.get("disk", "OFF")
    if fw_status not in ("ON", "OFF") or disk_status not in ("ON", "OFF"):
        return jsonify({"error": "Invalid Device Status"}), 400
    expected_payload = f"{user_id}:{fw_status}:{disk_status}:{client_ts}"

    expected_sig = hmac.new(
        current_app.config["AGENT_SECRET_KEY"].encode('utf-8'),
        expected_payload.encode('utf-8'),
        hashlib.sha256
    ).hexdigest()

    # 防止时序攻击
    if not hmac.compare_digest(expected_sig, client_sig):
        record_audit(user_id, "安全警告", "探针签名校验失败，数据存在被篡改或伪造风险", get_client_ip())
        return jsonify({"error": "Invalid Signature"}), 403
    conn = get_db_connection()
    try:
        exists = conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone()
    finally:
        conn.close()
    if not exists:
        return jsonify({"error": "用户不存在"}), 404
    # ==========================================
    redis_client.set(f"device_{user_id}", json.dumps(device_info), ex=20)
    redis_client.set(f"last_device_beat_{user_id}", time.time(), ex=20)

    if fw_status == "OFF" or disk_status == "OFF":
        redis_client.set(f"s_device_{user_id}", 0)
        record_audit(user_id, "当前设备存在风险", "安全防护降级", "Agent")
    else:
        redis_client.set(f"s_device_{user_id}", 100)
    return jsonify({"status": "success"})

@bp.route('/api/normal_data', methods=['GET'])
@api_rate_limit(max_requests=5, window_seconds=1)
@zero_trust_pep(resource_level="public")
def get_normal_data(): return jsonify({"message": "访问成功", "data": "普通业务数据"})

@bp.route('/api/top_secret', methods=['GET'])
@api_rate_limit(max_requests=5, window_seconds=1)
@zero_trust_pep(resource_level="top_secret")
def get_top_secret(): return jsonify({"message": "访问成功", "data": "高保密数据"})
