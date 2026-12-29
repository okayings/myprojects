# EEGAgent · 脑电分析工作台

面向阿尔茨海默症研究，将脑电波形预览、离线分析和报告查询集中在同一工作台。LangGraph 编排情绪识别与身份核验任务，MCP 调用分析工具，SQLite 保存任务状态。

## 启动工作台

在本目录运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[service,capture]"
.\.venv\Scripts\python.exe -m eeg_memory.web_ui --port 8876
```

打开 [脑电研究工作台](http://127.0.0.1:8876/)。

1. 在首页启动合成信号采集，观察波形、采集时长和会话状态。
2. 在分析页打开「离线情绪分析验证」，查看归档样例的情绪识别结果。
3. 在报告列表打开一条记录，回看采集信息和分析结果。

[工作台界面](eeg_memory/web/workbench.js) · [服务入口](eeg_memory/web_ui.py) · [分析工具](scripts/) · [长期记忆架构](docs/MEMORY_ARCHITECTURE.md) · [MemOS 配置](support/memos/)
