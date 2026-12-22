# 康复教练实验副本

现有 `MoGe/UI3D.py` 等文件作为 baseline，只读复用。Agent 的新增代码、界面适配和迭代均放在本目录。`baseline_manifest.json` 记录本轮开始时 9 个相关源码文件的 SHA256。

面试命令行演示和冻结评测可在独立的 Windows Python 3.10 环境安装复跑。新机器的步骤、最小文件布局和干净环境验证见[现场演示指南](../../docs/interview/p3_live_walkthrough.md#新电脑上的命令行演示准备)。

在项目根目录运行：

```powershell
.\venv\Scripts\python.exe .\MoGe\agent_copy\UIAgent.py
```

医护端菜单“患者与训练配置”只显示患者信息、训练配置和观察备注。首次默认离线模式；选择 DeepSeek 并保存配置后可使用已加密保存的连接凭据。

患者在游戏下方用“不累 / 有点累 / 想休息 / 不舒服 / 休息好了”按钮反馈。有点累时按医护配置调整评分参考；时长只生成建议，必须由医护确认。不改目标步数。休息暂停有效训练计时，不舒服等待医护处理。

结构：LangGraph 工作流 + ReAct 工具循环 + 真正的 MCP stdio 服务 + 执行 Harness + 分层 Memory 管理。周期、疲劳点和医护原始观察完整存档，模型只检索有界摘要。

后续迭代按[总体架构与开源对照](../../docs/rehab_agent_architecture.md)推进。先验证记录和恢复，再打通医护确认与跨次记忆，最后用冻结评测决定是否升级检索。

P0 第一批已实现日志序号与半行恢复、按事件 ID 去重导入，以及医护备注写入失败时保留输入。已有真实 Qt、教练进程重启和 `test_1` 回归证据。见[日志恢复报告](../../docs/p0_journal_recovery_report.md)。

患者反馈及医护时长确认现在分别用一条记录保存事件和生效状态。时长确认写入失败时保留原目标和草案。见[业务提交与恢复报告](../../docs/p0_training_transition_report.md)。

医护在「患者与训练配置」可以确认待审摘要及查看跨次自报疲劳比较。已有11个离线工作流场景和5项 Qt 审核验证，见[训练摘要审核报告](../../docs/p1_training_review_report.md)。

当最近结束训练已有审核摘要、原时长确认和完整训练条件时，界面会提供下次时长提案。独立确认后仍需要在下次开始前勾选采用，归档保存实际秒数与来源。见[提案与采用报告](../../docs/p1_next_duration_report.md)。

当前记忆检索、对照实验与失败案例见[记忆升级报告](../../docs/interview/memory_upgrade_report.md)，学习路线见[面试准备入口](../../docs/interview/README.md)。[前一轮报告](../../docs/agent_copy_feedback_upgrade_report.md)与[第一轮报告](../../docs/rehab_agent_workflow.md)保留历史实现记录，时长规则以当前报告为准。

2026-12-03新增：合并历史状态读取、状态时间索引，以及最多两个等义查询的检索回退。回退由ReAct工具参数`query_variants`提供，保留原问题与来源；纯BM25与离线模式不会自动调用模型改写。最新实现及限制见[本次优化报告](../../docs/interview/memory_retrieval_20261203_report.md)。

前轮补充：新增记忆引用时序校验、跨策略版本缓存检查、401/402退避和医护端诊断，当轮策略标记`rehab-memory-4`。真实模型定向实验的成功与402失败分别保留，见[引用与服务处理报告](../../docs/interview/memory_evidence_20261203_report.md)。

Qt请求在提交时冻结为独立快照，防止后续休息操作改写排队中的活动区间；无效JSON输入在合并队列前拦截。34项传输检查、2项前后复现和17项Qt回归通过，见[异步快照报告](../../docs/interview/async_snapshot_20261203_report.md)。

策略5让医护摘录保留完整原句和 `source_span`，歧义短语需补充限定信息。12个定向案例由1/12到12/12，198项相关回归断言通过。详见[摘录修复报告](../../docs/interview/note_context_20261203_report.md)。

策略 `rehab-memory-6` 在主检索回传证据时补齐原句，为超预算的证据记录原因。9个定向案例由3/9到9/9，旧检索集逐题结果一致。详见[检索上下文报告](../../docs/interview/retrieval_context_20261203_report.md)。

策略 `rehab-memory-7` 在每次 ReAct 模型调用前检查 24 KiB 消息预算，并按实际交付结果校验引用。详见[输入预算和复现](../../docs/interview/context_budget_20261203_report.md)。

策略 `rehab-memory-8` 要求跨次疲劳比较具有两次已知的响应方式。问答评测已增加必需证据校验。见[裁判分歧及修复](../../docs/interview/judge_disagreement_20261203_report.md)。

策略 `rehab-memory-9` 对「有人扶」「搭把手」等明确的扶持口语，先核对医护证据原文主题，再按需尝试本地扶持检索词。用同一组历史缓存题复评，16/18 提升至 17/18。 [改动及验证](../../.agent-work/plan.md)

不启动视频、无需模型费用的记忆演示：

```powershell
.\venv\coach\Scripts\python.exe .\MoGe\agent_copy\memory_demo.py --case fatigue
```

可复现评测命令见 [benchmarks/README.md](benchmarks/README.md)。Stride 的合成业务评测另有独立的 [LongMemEval-S 公开会话检索对照](../../docs/p2_public_retrieval_audit.md)。

第一次读代码可先运行 `memory_demo.py --case feedback`：它演示患者反馈前后、同ID重传、医护确认的数值变化与SQLite归档，不启动LangGraph或调用LLM。用途是理解本地策略、长期记录和checkpoint的职责区别。

`memory_demo.py --case closed_loop` 一次跑完两次训练、审批与证据引用，包含正常模型替身和两类故障演练。默认零API调用，见[现场演示](../../docs/interview/p3_live_walkthrough.md)。

API Key 保存在本机用户加密文件或环境变量中，不存入本目录。Agent 依赖位于独立 `venv/coach`，不修改视觉环境。
