"""Administrative identities, audit queries and vouch operations."""
import json
import math
import sqlite3
import time
from contextlib import closing
from flask import Blueprint, current_app, jsonify, request
from werkzeug.security import generate_password_hash

from ..db import get_db_connection, record_audit
from ..infrastructure import redis_client
from ..security import get_client_ip, get_current_user_id, zero_trust_pep

bp = Blueprint("admin", __name__)


def identity_fields(data):
    if not isinstance(data, dict):
        raise ValueError("请求格式错误")
    role, department, score = data.get("role"), data.get("department"), data.get("base_score")
    if role not in ("admin", "employee", "contractor", "pending"):
        raise ValueError("请选择有效的角色")
    if not isinstance(department, str) or not department.strip():
        raise ValueError("部门不能为空")
    if (not isinstance(score, (int, float)) or isinstance(score, bool) or
            not math.isfinite(score) or not 0 <= score <= 100 or int(score) != score):
        raise ValueError("初始信任分须为 0–100 的整数")
    return role, department.strip(), int(score)


def list_identity_page(conn, args):
    try:
        page = int(args.get("page", 1))
        size = int(args.get("page_size", 20))
    except (TypeError, ValueError):
        raise ValueError("页码和每页数量必须为整数") from None
    if page < 1 or not 1 <= size <= 100:
        raise ValueError("页码必须为正数，每页数量为 1–100")
    search = args.get("q", "").strip()
    role = args.get("role", "").strip()
    department = args.get("department", "").strip()
    conditions = []
    values = []
    if role:
        if role not in ("admin", "employee", "contractor", "pending"):
            raise ValueError("无效角色筛选")
        conditions.append("role = ?")
        values.append(role)
    if department:
        conditions.append("department = ?")
        values.append(department)
    if search:
        escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        pattern = "%" + escaped + "%"
        conditions.append("(id LIKE ? ESCAPE '!' OR role LIKE ? ESCAPE '!' OR department LIKE ? ESCAPE '!')")
        values.extend([pattern] * 3)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    total = conn.execute("SELECT COUNT(*) FROM users" + where, values).fetchone()[0]
    directory_total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    page = min(page, max(1, (total + size - 1) // size))
    rows = conn.execute(
        "SELECT id, role, department, base_score FROM users" + where
        + " ORDER BY id LIMIT ? OFFSET ?",
        [*values, size, (page - 1) * size],
    ).fetchall()
    departments = [row[0] for row in conn.execute("SELECT DISTINCT department FROM users ORDER BY department")]
    return {
        "items": [dict(row) for row in rows], "total": total, "directory_total": directory_total,
        "page": page, "page_size": size, "departments": departments,
    }

@bp.route('/admin')
@bp.route('/api/admin/users', methods=['GET', 'POST'])
@zero_trust_pep(resource_level="admin_panel")
def admin_users_api():
    if request.method == 'GET':
        with closing(get_db_connection()) as conn:
            if any(key in request.args for key in ("page", "page_size", "q", "role", "department")):
                # A single read snapshot keeps totals and the displayed page consistent.
                conn.execute("BEGIN")
                try:
                    return jsonify(list_identity_page(conn, request.args))
                except ValueError as error:
                    return jsonify({"error": str(error)}), 400
            users = conn.execute('SELECT id, role, department, base_score FROM users ORDER BY id').fetchall()
        return jsonify([dict(u) for u in users])
    else:
        data = request.get_json(silent=True)
        try:
            role, department, score = identity_fields(data)
            user_id = data.get("id")
            if not isinstance(user_id, str) or not user_id.strip():
                raise ValueError("账号 ID 不能为空")
            user_id = user_id.strip()
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        default_pwd = generate_password_hash(current_app.config["INITIAL_PASSWORD"])
        try:
            with closing(get_db_connection()) as conn, conn:
                conn.execute(
                    'INSERT INTO users (id, role, department, base_score, mfa_secret, password_hash) VALUES (?, ?, ?, ?, ?, ?)',
                    (user_id, role, department, score, '', default_pwd))
            with redis_client.pipeline() as pipe:
                pipe.set(f"s_behavior_{user_id}", score)
                pipe.set(f"s_network_{user_id}", 100)
                pipe.set(f"s_device_{user_id}", 100)
                pipe.execute()
            return jsonify({"status": "success", "message": "添加成功，初始密码已配置"})
        except sqlite3.IntegrityError:
            return jsonify({"error": "用户已存在"}), 400

@bp.route('/api/admin/users/<user_id>', methods=['PUT', 'DELETE'])
@zero_trust_pep(resource_level="admin_panel")
def admin_user_ops(user_id):
    if request.method == 'PUT':
        try:
            role, department, score = identity_fields(request.get_json(silent=True))
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        with closing(get_db_connection()) as conn, conn:
            result = conn.execute('UPDATE users SET role=?, department=?, base_score=? WHERE id=?',
                                  (role, department, score, user_id))
            if result.rowcount == 0:
                return jsonify({"error": "用户不存在"}), 404
        redis_client.set(f"s_behavior_{user_id}", score)
    else:
        with closing(get_db_connection()) as conn, conn:
            result = conn.execute('DELETE FROM users WHERE id=?', (user_id,))
            if result.rowcount == 0:
                return jsonify({"error": "用户不存在"}), 404
        redis_client.delete(f"s_behavior_{user_id}")
    redis_client.set(f"jwt_revoke_{user_id}", time.time())
    return jsonify({"status": "success"})

@bp.route('/api/admin/unblock/<target_user_id>', methods=['POST'])
@zero_trust_pep(resource_level="admin_panel")
def admin_unblock_user(target_user_id):
    conn = get_db_connection()
    user_data = conn.execute('SELECT base_score FROM users WHERE id = ?', (target_user_id,)).fetchone()
    conn.close()

    if not user_data: return jsonify({"error": "用户不存在"}), 404

    redis_client.set(f"mfa_fail_{target_user_id}", 0)
    redis_client.set(f"s_behavior_{target_user_id}", user_data['base_score'])
    redis_client.set(f"s_network_{target_user_id}", 100)
    redis_client.set(f"s_device_{target_user_id}", 100)
    redis_client.set(f"last_active_{target_user_id}", time.time())

    # 重置设备心跳时间戳，给予15秒的宽限期等待探针连入
    redis_client.set(f"last_device_beat_{target_user_id}", time.time())

    # 解封后需重新登录，不能恢复已吊销的旧令牌。
    redis_client.set(f"jwt_revoke_{target_user_id}", time.time())

    # 同步清理可能残留的辅助认证等待状态
    redis_client.delete(f"pending_vouch_{target_user_id}")
    redis_client.delete(f"vouch_approved_{target_user_id}")

    admin_id = get_current_user_id()
    record_audit(admin_id, "系统管理", f"执行应急解封: {target_user_id}", get_client_ip())
    return jsonify({"status": "success", "message": f"用户已成功解除封控！"})

@bp.route('/api/admin/logs', methods=['GET'])
@zero_trust_pep(resource_level="admin_panel")
def admin_get_logs():
    conn = get_db_connection()
    logs = conn.execute(
        'SELECT timestamp, user_id, action, detail, ip_address FROM audit_logs ORDER BY id DESC LIMIT 100').fetchall()
    conn.close()
    return jsonify([dict(l) for l in logs])

@bp.route('/api/admin/vouches', methods=['GET'])
@zero_trust_pep(resource_level="admin_panel")
def get_pending_vouches():
    keys = redis_client.scan_iter(match="pending_vouch_*")
    vouches = []
    for k in keys:
        uid = k.split("pending_vouch_")[1]
        timestamp = redis_client.get(k)
        if timestamp is not None:
            vouches.append({"user_id": uid, "timestamp": float(timestamp)})
    return jsonify(vouches)

@bp.route('/api/admin/vouches/<target_user>', methods=['POST'])
@zero_trust_pep(resource_level="admin_panel")
def approve_vouch(target_user):
    admin_id = get_current_user_id()
    if admin_id == target_user:
        return jsonify({"error": "禁止为自身辅助认证"}), 400

    if redis_client.exists(f"pending_vouch_{target_user}"):
        redis_client.delete(f"pending_vouch_{target_user}")

        # 存储结构化数据，包含批准人和时间戳
        vouch_data = {
            "approver": admin_id,
            "approved_at": time.time(),
            "client_ip": get_client_ip()
        }
        # 设置更短的有效期，过期自动作废
        redis_client.set(f"vouch_approved_{target_user}", json.dumps(vouch_data), ex=120)

        record_audit(admin_id, "安全辅助认证", f"批准了 {target_user} 的临时提权申请", get_client_ip())
        return jsonify({"status": "success", "message": "辅助认证已生效，有效期 120 秒"})
    return jsonify({"error": "申请已过期或不存在"}), 404

@bp.route('/api/admin/dashboard_summary', methods=['GET'])
@zero_trust_pep(resource_level="admin_panel")
def admin_dashboard_summary():
    conn = get_db_connection()
    try:
        conn.execute("BEGIN")
        # 1. 统计总用户数
        user_count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]

        # 2. 计算平均基准分
        avg_score_row = conn.execute('SELECT AVG(base_score) FROM users').fetchone()[0]
        avg_score = round(avg_score_row, 1) if avg_score_row else 0
        role_counts = [dict(row) for row in conn.execute(
            "SELECT role, COUNT(*) AS count FROM users GROUP BY role ORDER BY count DESC, role"
        )]
        department_counts = [dict(row) for row in conn.execute(
            "SELECT department, COUNT(*) AS count FROM users GROUP BY department ORDER BY count DESC, department"
        )]

        # 3. 统计今日安全拦截次数
        blocks_today = conn.execute('''
            SELECT COUNT(*) FROM audit_logs 
            WHERE timestamp >= date('now', 'localtime') 
            AND (action LIKE '%阻断%' OR action LIKE '%拦截%' OR action LIKE '%警告%' OR action LIKE '%熔断%')
        ''').fetchone()[0]
    finally:
        conn.close()

    # 4. 从 Redis 动态计算当前在线（活跃）实体数
    # 定义：过去 1 小时内（3600秒）有请求交互的视为在线实体
    active_keys = redis_client.scan_iter(match="last_active_*")
    online_count = 0
    current_time = time.time()

    for key in active_keys:
        last_time = float(redis_client.get(key) or 0)
        if current_time - last_time < 3600:
            online_count += 1

    return jsonify({
        "status": "success",
        "data": {
            "total_users": user_count,
            "online_entities": online_count,
            "avg_trust_score": avg_score,
            "threat_blocks_today": blocks_today,
            "role_counts": role_counts,
            "department_counts": department_counts
        }
    })
