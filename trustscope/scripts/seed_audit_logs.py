from backend.config import load_settings
from backend.db import initialize_database, get_db_connection
import random
from datetime import datetime, timedelta


def generate_mock_audit_logs():
    print("🚀 开始快速生成 UEBA 训练所需的审计日志流水...")

    settings = load_settings()
    initialize_database(settings.db_path, settings.initial_password)
    conn = get_db_connection(settings.db_path)
    cursor = conn.cursor()

    # 定义测试实体
    normal_users = ['liu_taihong', 'wang_wu', 'zhang_san', 'li_si','lby','myq']
    hacker_user = 'evil_contractor'

    # 动作池（严格对应你系统中的预设关键字）
    normal_actions = ["身份认证", "ABAC 策略放行", "提权成功"]
    risk_actions = ["策略阻断", "触发滑动窗口熔断", "设备风险", "环境突变"]

    now = datetime.now()
    log_count = 0

    # 1. 为正常用户生成大量“良性”日志 (过去 12 小时内)
    for user in normal_users:
        # 每个正常用户随机生成 20 - 50 条操作
        for _ in range(random.randint(20, 50)):
            # 随机往前推几小时到几分钟
            past_time = now - timedelta(hours=random.uniform(0, 12))
            action = random.choice(normal_actions)
            ip = f"192.168.1.{random.randint(10, 50)}"

            cursor.execute('''
                INSERT INTO audit_logs (timestamp, user_id, action, detail, ip_address) 
                VALUES (?, ?, ?, ?, ?)
            ''', (past_time.strftime('%Y-%m-%d %H:%M:%S'), user, action, "正常业务访问", ip))
            log_count += 1

    # 2. 为内鬼生成少量的“高危”日志 (集中在过去 1 小时内，模拟突发攻击)
    for _ in range(15):
        past_time = now - timedelta(minutes=random.uniform(5, 60))
        # 内鬼混合了良性和高危动作，体现行为变异
        action = random.choice(risk_actions if random.random() > 0.3 else normal_actions)
        ip = "45.33.12.8"  # 异地IP

        cursor.execute('''
            INSERT INTO audit_logs (timestamp, user_id, action, detail, ip_address) 
            VALUES (?, ?, ?, ?, ?)
        ''', (past_time.strftime('%Y-%m-%d %H:%M:%S'), hacker_user, action, "疑似异常探测", ip))
        log_count += 1

    conn.commit()
    conn.close()

    print(f"✅ 成功写入 {log_count} 条模拟审计日志！")
    print("👉 现在切回运行着 ueba_analyzer.py 的终端，等待最多 15 秒...")


if __name__ == '__main__':
    generate_mock_audit_logs()