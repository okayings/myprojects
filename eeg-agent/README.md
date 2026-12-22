# EEGAgent 多智能体辅助分析

面向阿尔茨海默症患者的脑电采集与分析研究原型，支持情绪识别、EEG 身份核验、LangGraph 多 Agent 工作流、MCP 工具、SQLite 状态、长期记忆与 Web 工作台。

本目录整理自当前开发中的 eegagent-memory-lab 应用。

## 本地启动

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[service,capture]"
.\.venv\Scripts\python.exe -m eeg_memory.web_ui --port 8876
```

浏览器访问 http://127.0.0.1:8876/。可使用合成采集及离线工具。真实采集、冻结模型推理及 LLM 服务需要各自的合法数据、模型文件和本地配置。

- `eeg_memory/` 业务代码及界面。
- `scripts/` 模型准备、离线验证等工具。
- `tests/` 自动化测试。
- `support/memos/` MemOS 运行依赖与锁文件。
- [记忆架构](docs/MEMORY_ARCHITECTURE.md) · [系统集成方案](docs/SYSTEM_INTEGRATION_PLAN.md)。
