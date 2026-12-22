from backend.config import load_settings
from backend.db import get_db_connection
import os


def generate_funnel_report():
    db_path = load_settings().db_path
    if not os.path.exists(db_path):
        print("找不到配置的数据库，请检查 TRUSTSCOPE_DB_PATH。")
        return

    # 连接数据库
    conn = get_db_connection(db_path)
    cursor = conn.cursor()

    print("\n" + "=" * 50)
    print(" 零信任网关防御压测数据")
    print("=" * 50 + "\n")

    try:
        # 第 1 层：总请求量 (所有日志的总和)
        cursor.execute("SELECT count(*) FROM audit_logs")
        total_requests = cursor.fetchone()[0]
        print(f"系统接收测试请求总量 \t-> {total_requests} 次")

        # 第 2 层：滑动窗口拦截量 (防 DDOS)
        cursor.execute("SELECT count(*) FROM audit_logs WHERE action IN ('触发滑动窗口熔断', '高频攻击聚合')")
        ddos_blocked = cursor.fetchone()[0]
        print(f"滑动窗口拦截量 (防DDOS) \t-> {ddos_blocked} 次")

        # 第 3 层：JWT 与探针防伪造拦截量
        cursor.execute("SELECT count(*) FROM audit_logs WHERE action = '安全警告' OR detail LIKE '%伪造%'")
        fake_blocked = cursor.fetchone()[0]
        print(f"JWT与防伪造签名拦截量 \t-> {fake_blocked} 次")

        # 第 4 层：UEBA AI 拦截量 (包含智能熔断和环境突变导致的降级)
        cursor.execute("SELECT count(*) FROM audit_logs WHERE action IN ('AI 智能熔断', '阶梯认证')")
        ueba_blocked = cursor.fetchone()[0]
        print(f"UEBA动态降级拦截量 \t-> {ueba_blocked} 次")

        # 第 5 层：ABAC 越权拦截量
        cursor.execute("SELECT count(*) FROM audit_logs WHERE action = 'ABAC 越权拦截'")
        abac_blocked = cursor.fetchone()[0]
        print(f"ABAC细粒度越权拦截量 \t-> {abac_blocked} 次")

        # 最终：合法放行量
        cursor.execute("SELECT count(*) FROM audit_logs WHERE action = 'ABAC 策略放行'")
        passed = cursor.fetchone()[0]
        print(f"\n最终放行：合法业务请求通行量 \t-> {passed} 次")

        # 计算放行率
        if total_requests > 0:
            pass_rate = (passed / total_requests) * 100
            print(f"整体有效放行率: {pass_rate:.2f}%")

    except Exception as e:
        print(f"读取数据时发生错误: {e}")
    finally:
        conn.close()
        print("\n" + "=" * 50)


if __name__ == "__main__":
    generate_funnel_report()