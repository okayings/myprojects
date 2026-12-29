# Stride · 步态分析与康复训练

Stride 将视频中的步态周期与患者的训练反馈关联起来，帮助医护人员比较多次训练表现，制定下一次训练计划。

| 操作 | 入口 | 输出 |
| --- | --- | --- |
| 导入录像或连接摄像头 | [步态分析](MoGe/UI3.0.py) | 导出 CSV，逐周期记录左右脚支撑时间、摆动时间和参考足 |
| 开展三维训练 | [训练界面](MoGe/UI3D.py) | 在三维场景中查看训练进度 |
| 记录疲劳反馈并审核训练摘要 | [康复教练](MoGe/agent_copy/) | 查看跨次疲劳变化和下次训练时长建议 |
| 对照足底压力仪数据 | [周期对齐工具](tools/gait_pressure_alignment/) | 按时间匹配两套设备记录的步态周期 |

## 启动康复教练

在本目录的 Python 环境中安装依赖，配置 MoGe 权重和视频源后运行以下命令。

```powershell
python -m pip install -r requirements.txt -r MoGe/requirements_patient3d.txt -r MoGe/agent_copy/requirements_agent.txt
python MoGe/agent_copy/UIAgent.py
```

在「患者与训练配置」中选择患者并设置训练目标。训练时通过界面下方的按钮记录疲劳和休息，结束后返回配置页审核摘要。

## 核心实现

MediaPipe 与 MoGe 提取人体姿态和深度信息。LangGraph 编排训练流程，MCP 连接训练工具，SQLite 与 BM25 支持历史记录检索。

[工作流架构](docs/rehab_agent_architecture.md) · [记忆检索评测](MoGe/agent_copy/benchmarks/)
