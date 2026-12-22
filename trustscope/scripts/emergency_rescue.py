"""Explicit local operator recovery for a blocked identity."""
import argparse
import time
from contextlib import closing

from backend.config import load_settings
from backend.db import get_db_connection, record_audit
from backend.infrastructure import make_redis


def emergency_unlock(user_id):
    settings = load_settings()
    with closing(get_db_connection(settings.db_path)) as conn:
        user = conn.execute("SELECT base_score FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        raise ValueError("找不到用户的基线数据")
    cache = make_redis(settings)
    now = time.time()
    with cache.pipeline() as pipe:
        pipe.set(f"mfa_fail_{user_id}", 0)
        pipe.set(f"s_behavior_{user_id}", user["base_score"])
        pipe.set(f"s_network_{user_id}", 100)
        pipe.set(f"s_device_{user_id}", 100)
        pipe.set(f"last_active_{user_id}", now)
        pipe.set(f"last_device_beat_{user_id}", now, ex=20)
        pipe.delete(f"pending_vouch_{user_id}", f"vouch_approved_{user_id}")
        pipe.set(f"jwt_revoke_{user_id}", now)
        pipe.execute()
    record_audit(user_id, "本地应急解封", "由本机运维命令重置信任状态", "Local operator")
    print("解封成功。请重新登录并在 15 秒内连接设备探针。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", help="要恢复的账号 ID")
    args = parser.parse_args()
    target = (args.user or input("请输入需要抢险解封的账号 ID: ")).strip()
    if not target:
        parser.error("账号 ID 不能为空")
    emergency_unlock(target)


if __name__ == "__main__":
    main()
