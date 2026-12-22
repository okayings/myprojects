# 步态视觉分析及个性化康复 Agent

基于 MediaPipe、MoGe、LangGraph、MCP、SQLite 和 BM25 的步态分析及康复训练研究原型。

- `MoGe/UI3.0.py`、`MoGe/UI3D.py`：视觉步态分析与训练界面。
- `MoGe/agent_copy/`：ReAct 工作流、工具服务、Harness、长期记忆与训练逻辑。
- `MoGe/patient3d_assets/`：本地交互演示资源及来源说明。
- `MoGe/agent_copy/benchmarks/`：合成业务记忆评测及公开会话检索脚本。
- [Agent 架构](docs/rehab_agent_architecture.md) · [Agent 使用说明](MoGe/agent_copy/README.md)。

运行时安装根目录 `requirements.txt`、`MoGe/requirements_patient3d.txt` 和 Agent 所需依赖。MoGe 模型权重、采集设备、视频及本地凭据需要由项目使用者自行配置；本仓库提供源码及合成评测用例。
