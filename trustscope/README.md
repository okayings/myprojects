# TrustScope · 零信任访问控制

TrustScope 根据设备状态和用户行为持续评估信任度，并结合资源策略决定访问权限。用户在门户完成多因素验证，管理员在工作台查看访问记录和策略执行结果。

## 体验两个角色

在本目录打开两个终端。第一个终端启动模拟接口。

```powershell
cd frontend
npm ci
npm run demo:api
```

第二个终端启动管理端和用户门户。

```powershell
cd frontend
npm run dev:demo
```

打开 [TrustScope](http://127.0.0.1:17820/)，使用内存演示数据浏览两个角色的操作流程。

| 角色 | 操作 | 查看结果 |
| --- | --- | --- |
| 管理员 | 打开安全概览，查看身份目录和信任策略 | 用户状态、策略配置、访问审计记录 |
| 普通用户 | 在门户选择资源，按提示完成验证 | 当前信任状态与资源访问结果 |

[设备探针与行为分析](agents/) · [信任度计算](backend/trust.py) · [资源访问决策](backend/routes/resources.py) · [用户门户](frontend/src/views/Portal.vue)

## 运行 Flask 服务

启动 Redis，在本目录初始化 SQLite 演示数据库并启动后端。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.init_db --seed-demo
.\.venv\Scripts\python.exe -m backend
```

[前端连接步骤](frontend/) · [数据库、Redis 和密钥配置](backend/config.py)
