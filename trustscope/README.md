# TrustScope 动态零信任访问控制系统

Flask、Redis、SQLite 和 Vue 3 组成的零信任身份与访问管理原型。

- `backend/` Flask 应用、JWT 与 TOTP、安全策略、身份目录和审计接口。
- `agents/` 终端心跳探针与 UEBA 分析器。
- `frontend/` Vue 3 管理后台与用户门户（最新重构版）。
- `scripts/` 数据库初始化、身份导入及实验工具。
- `tests/` 网关及运行验证。

## 启动

安装 Python 依赖并准备本地 Redis 服务，然后运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.init_db --seed-demo
.\.venv\Scripts\python.exe -m backend
```

另开终端运行前端：

```powershell
cd frontend
npm ci
$env:VITE_API_BASE="http://127.0.0.1:5000"
npm run dev
```

也可以运行前端 README 中的本地模拟 API。真实 Redis 服务、SQLite 数据、模型和本地凭据需单独配置；初始数据库可由初始化脚本生成。支持以 `TRUSTSCOPE_DB_PATH`、`TRUSTSCOPE_REDIS_URL`、`TRUSTSCOPE_JWT_SECRET`、`TRUSTSCOPE_AGENT_SECRET` 选择本地配置。
