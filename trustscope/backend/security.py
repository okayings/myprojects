"""Token validation, context monitoring and authorization policies."""
from functools import wraps
import time
import uuid
import jwt
from flask import current_app, request, jsonify

from .db import get_db_connection, record_audit
from .infrastructure import redis_client
from .trust import bayesian_update, get_trust_score

def get_client_ip():
    simulate_ip = request.headers.get("X-Simulate-IP")
    if (current_app.config["ALLOW_SIMULATED_IP"] and request.remote_addr in ("127.0.0.1", "::1")
            and simulate_ip):
        return simulate_ip
    return request.remote_addr or "Unknown"

def get_current_user_id():
    auth_header = request.headers.get('Authorization')
    if auth_header and auth_header.startswith('Bearer '):
        token = auth_header.split(" ")[1]
        try:
            payload = jwt.decode(token, current_app.config['SECRET_KEY'], algorithms=["HS256"])
            user_id = payload['sub']
            iat = payload.get('iat', 0)

            # JWT吊销黑名单校验
            revoke_ts = redis_client.get(f"jwt_revoke_{user_id}")
            if revoke_ts and iat < float(revoke_ts):
                return None

            return user_id
        except (jwt.InvalidTokenError, KeyError, ValueError):
            return None
    return None

def check_network_context():
    if not request.path.startswith('/api/') or request.path in ['/api/login', '/api/register', '/api/report_status']:
        return

    user_id = get_current_user_id()
    current_ip = get_client_ip()

    if user_id and current_ip:
        last_ip = redis_client.get(f"ip_{user_id}")
        if last_ip and last_ip != current_ip:
            redis_client.set(f"s_network_{user_id}", 30)
            bayesian_update(user_id, 'ip_drift')
            record_audit(user_id, "网络环境变化", f"发生 IP 漂移", current_ip)
        redis_client.set(f"ip_{user_id}", current_ip)

def api_rate_limit(max_requests=5, window_seconds=1):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            identifier = get_current_user_id() or get_client_ip()
            endpoint = request.endpoint
            redis_key = f"rate_limit:{endpoint}:{identifier}"
            current_time = time.time()
            member = f"{current_time}-{uuid.uuid4().hex[:8]}"
            pipe = redis_client.pipeline()
            # 记录本次请求
            pipe.zadd(redis_key, {member: current_time})
            # 剔除滑动窗口之外的旧请求记录
            pipe.zremrangebyscore(redis_key, 0, current_time - window_seconds)
            # 统计当前窗口内剩余的有效请求数
            pipe.zcard(redis_key)
            pipe.expire(redis_key, window_seconds + 1)
            results = pipe.execute()
            req_count = results[2]
            if req_count > max_requests:
                blocked_count = req_count - max_requests
                if blocked_count == 1:
                    record_audit(identifier, "触发滑动窗口熔断", f"监测到临界点高频重放，启动防 DDOS 拦截",
                                 get_client_ip())
                elif blocked_count % 50 == 0:
                    record_audit(identifier, "高频攻击聚合", f"滑动时间窗内已累计拦截 {blocked_count} 次恶意流量",
                                 get_client_ip())
                return jsonify({"error": "Too Many Requests", "message": f"请求频率超限！请稍后再试。"}), 429
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ABAC 基于属性的动态授权
def zero_trust_pep(resource_level="public"):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user_id = get_current_user_id()
            current_ip = get_client_ip()
            if not user_id: return jsonify({"error": "Unauthorized"}), 401


            conn = get_db_connection()
            user_data = conn.execute('SELECT role, department FROM users WHERE id = ?', (user_id,)).fetchone()
            conn.close()

            if not user_data:
                return jsonify({"error": "Unauthorized"}), 401

            role = user_data['role']
            if role == "pending":
                return jsonify({"error": "Forbidden", "message": "身份尚未通过管理员审批"}), 403
            if resource_level in ("admin_panel", "top_secret") and role != "admin":
                record_audit(user_id, "ABAC 越权拦截", "非管理员越权访问", current_ip)
                return jsonify({"error": "Forbidden", "message": "权限不足，仅限管理员访问"}), 403
            current_score, _, s_n, _ = get_trust_score(user_id)

            # 1. 基础拦截：< 60分熔断
            if current_score < 60:
                redis_client.set(f"jwt_revoke_{user_id}", time.time())
                record_audit(user_id, "策略阻断", f"分数过低({current_score})，请联系管理员提权", current_ip)
                return jsonify({"message": "安全分数低于底线，访问拒绝"}), 403

            # 基于资源敏感度动态判断提权
            needs_elevation = True
            if resource_level == "public" and current_score >= 75:
                needs_elevation = False
            elif resource_level == "top_secret" and current_score >= 90:
                needs_elevation = False

            # 分角色差异化动态提权逻辑
            if needs_elevation:
                if role == 'admin':
                    # 管理员: 60-79 需担保+MFA
                    if 60 <= current_score < 80:
                        vouch_data_str = redis_client.get(f"vouch_approved_{user_id}")
                        if not vouch_data_str:
                            redis_client.set(f"pending_vouch_{user_id}", time.time(), ex=300)
                            record_audit(user_id, "辅助认证", "触发管理员高危区间辅助认证", current_ip)
                            return jsonify({"error": "Vouch Required", "message": "高风险情况，需其他管理员辅助认证"}), 401
                        else:
                            record_audit(user_id, "阶梯认证", "辅助认证已通过，进入MFA增强认证", current_ip)
                            return jsonify({"error": "MFA Required", "message": "辅助认证已通过，请完成二维码动态验证"}), 401

                    # 管理员: 80-89 仅需 MFA
                    elif 80 <= current_score < 90:
                        record_audit(user_id, "阶梯认证", "触发MFA增强认证", current_ip)
                        return jsonify({"error": "MFA Required", "message": "中风险区间访问，需进行MFA密钥动态验证"}), 401

                else:
                    # 普通用户: 60-79 仅需 MFA
                    if 60 <= current_score < 80:
                        record_audit(user_id, "阶梯认证", "触发MFA增强认证", current_ip)
                        return jsonify({"error": "MFA Required", "message": "存在风险，需进行MFA密钥动态验证"}), 401

            # 3. 资源级 ABAC校验
            if resource_level == "top_secret":
                # 高保密资源硬性门槛：无论是否验证过MFA，最终计算分必须 >= 90
                if current_score < 90:
                    record_audit(user_id, "信任度权限不符合当前操作", f"信任度需要大于({current_score})", current_ip)
                    return jsonify(
                        {"error": "Forbidden", "message": f"高保密资源要求信任度 >= 90，当前信任度 {current_score}"}), 403

            elif resource_level == "public":
                # 新增：普通资源硬性门槛
                if current_score < 75:
                    record_audit(user_id, "信任度权限不符合当前操作", f"信任度需要大于({current_score})", current_ip)
                    return jsonify(
                        {"error": "Forbidden", "message": f"普通资源要求信任度 >= 75，当前信任度 {current_score}"}), 403

            return f(*args, **kwargs)

        return decorated_function

    return decorator
