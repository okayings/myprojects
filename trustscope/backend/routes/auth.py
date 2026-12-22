"""Account registration, password login and MFA."""
import sqlite3
import time

import jwt
import pyotp
from flask import Blueprint, current_app, jsonify, request
from werkzeug.security import generate_password_hash, check_password_hash

from ..db import get_db_connection, record_audit
from ..infrastructure import redis_client
from ..security import api_rate_limit, get_client_ip, get_current_user_id
from ..trust import bayesian_update

bp = Blueprint("auth", __name__)

@bp.route('/login')
@bp.route('/api/register', methods=['POST'])
@api_rate_limit(max_requests=2, window_seconds=1)
def register():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    user_id = data.get('id')
    password = data.get('password')
    current_ip = get_client_ip()

    if not isinstance(user_id, str) or not user_id.strip() or not isinstance(password, str) or not password:
        return jsonify({"error": "账号和密码不能为空"}), 400
    user_id = user_id.strip()

    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    if user:
        conn.close()
        return jsonify({"error": "该工号已被注册"}), 400

    pwd_hash = generate_password_hash(password)
    try:
        conn.execute(
            'INSERT INTO users (id, role, department, base_score, mfa_secret, password_hash) VALUES (?, ?, ?, ?, ?, ?)',
            (user_id, 'pending', 'Unknown', 0, '', pwd_hash))
        conn.commit()
        redis_client.set(f"s_behavior_{user_id}", 0)
        redis_client.set(f"s_network_{user_id}", 100)
        redis_client.set(f"s_device_{user_id}", 100)
        record_audit(user_id, "账号注册", "新用户提交注册，等待管理员审批", current_ip)
        return jsonify({"status": "success", "message": "注册成功！请等待管理员审批。"})
    except sqlite3.IntegrityError:
        return jsonify({"error": "该工号已被注册"}), 400
    finally:
        conn.close()

@bp.route('/api/login', methods=['POST'])
@api_rate_limit(max_requests=3, window_seconds=1)
def login():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    user_id = data.get('id')
    password = data.get('password')
    current_ip = get_client_ip()
    if not isinstance(user_id, str) or not user_id.strip() or not isinstance(password, str) or not password:
        return jsonify({"error": "账号和密码不能为空"}), 400
    user_id = user_id.strip()

    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()

    if user and user['password_hash'] and check_password_hash(user['password_hash'], password):
        issued_at = time.time()
        token = jwt.encode({
            'sub': user_id,
            'role': user['role'],
            'iat': issued_at,
            'exp': issued_at + 86400
        }, current_app.config['SECRET_KEY'], algorithm="HS256")
        if isinstance(token, bytes): token = token.decode('utf-8')

        redis_client.set(f"ip_{user_id}", current_ip)
        redis_client.set(f"last_active_{user_id}", time.time())
        record_audit(user_id, "身份认证", "已通过密码验证", current_ip)
        return jsonify({"status": "success", "token": token, "user_id": user_id, "role": user['role']})
    else:
        record_audit(user_id or "Unknown", "认证失败", "密码错误或账号不存在", current_ip)
        return jsonify({"error": "账号或密码错误"}), 401

@bp.route('/setup_mfa', methods=['GET'])
def setup_mfa():
    user_id = get_current_user_id()
    if not user_id: return jsonify({"error": "未授权"}), 401
    conn = get_db_connection()
    user_data = conn.execute('SELECT mfa_secret FROM users WHERE id = ?', (user_id,)).fetchone()
    secret = user_data['mfa_secret'] if user_data else None
    if not secret:
        secret = pyotp.random_base32()
        conn.execute('UPDATE users SET mfa_secret = ? WHERE id = ?', (secret, user_id))
        conn.commit()
    conn.close()
    totp = pyotp.TOTP(secret)
    return jsonify(
        {"message": "成功", "secret_key": secret, "uri": totp.provisioning_uri(name=user_id, issuer_name="ZT_System")})

@bp.route('/mfa_verify', methods=['POST'])
@api_rate_limit(max_requests=3, window_seconds=1)
def verify_mfa():
    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    user_id = get_current_user_id()
    code = data.get("code")
    current_ip = get_client_ip()

    if not user_id:
        return jsonify({"error": "未授权"}), 401
    if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
        return jsonify({"error": "请输入六位验证码"}), 400
    if int(redis_client.get(f"mfa_fail_{user_id}") or 0) >= 3:
        return jsonify({"error": "连续错误，已封锁，请联系系统管理员进行解锁。"}), 403
    conn = get_db_connection()
    user_data = conn.execute('SELECT mfa_secret FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()

    if not user_data or not user_data['mfa_secret']: return jsonify({"error": "未绑定 MFA"}), 400

    totp = pyotp.TOTP(user_data['mfa_secret'])
    if totp.verify(code):
        bayesian_update(user_id, 'mfa_success')
        redis_client.set(f"s_network_{user_id}", 100)
        redis_client.set(f"mfa_fail_{user_id}", 0)
        redis_client.delete(f"vouch_approved_{user_id}")
        record_audit(user_id, "认证成功", "MFA验证通过", current_ip)
        return jsonify({"message": "MFA 验证通过，动态提权成功。"})

    else:
        fails = redis_client.incr(f"mfa_fail_{user_id}")
        bayesian_update(user_id, 'mfa_fail')
        if fails >= 3:
            record_audit(user_id, "安全警告", "MFA认证阻断", current_ip)
            return jsonify({"error": "连续错误，已封锁，请联系系统管理员进行解锁。"}), 403
        return jsonify({"error": f"验证码错误。剩余 {3 - fails} 次"}), 401
