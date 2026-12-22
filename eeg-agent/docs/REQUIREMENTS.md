# 完整产品目标与需求追踪

更新日期：2026-12-06。后续计划按用户指示直接实施，每轮保存可审阅的进度与验证材料。[开发进度](PROGRESS.md)

## 总体定位

按用户最新澄清：开发面向阿尔茨海默症患者、集 EEG 数据采集与分析、情绪分析和 EEG 身份认证于一体的 EEGAgent。情绪分析是主要业务，身份认证是必需验证模块；记忆和多 Agent 是架构能力。既有自动化、UI、数据库、医护实时输入、搜索与报告需求全部保留。

为避免改变既有追踪编号，新增 F09 明确身份认证；此前将身份核验写作可选扩展的规划已纠正。当前数据证明的是工程链路，不能据此声称已在阿尔茨海默症患者上验证。目标患者场景的输入来源、界面语义与结果适用性在最终验收中单独说明，不默认开展新临床研究。

## 功能需求与验收证据

| ID | 用户要求 | 完整验收需要的证据 | 当前状态与规划 |
|---|---|---|---|
| F01 | 自动化采集 | 明确设备／SDK／协议下的连接、启动、时间戳、质量检查、丢包／断连恢复与落库；模拟回放单独标记 | EDF 回放与 LSL 软件链路已验收。物理设备样本与现场时钟待实测 |
| F02 | 自动化分析 | 真实数据经处理与情绪模型完成任务，具有独立划分与可追溯工具证据 | I03 真实 MAT 冻结模型与 EDF RMS Agent 链路、所属留出折及来源证据已验证；少量集成样本，未做新泛化评测 |
| F03 | 自动化出结论 | 结论与数值、模型、资料来源对应，表达不确定与缺项，复核／纠正可追溯 | I08/I09 可从当前本地状态版本和已核对证据组装研究结论，真实临床适用性待验证 |
| F04 | 可视化 UI | 实际页面可登录、注册及验证，查看采集、分析、报告、任务与记忆；桌宠反馈与独立配置 | 已验证合成采集及登记数据的医护工作台。真实设备监测和完整记忆视图待接入 |
| F05 | 数据库配置 | 配置入口、初始化、对象关联、读写、版本、恢复与约束验证 | I07-A 验证采集 SQLite 和信号目录配置、版本、重启恢复；保留独立任务、checkpoint 和 MemOS 配置 |
| F06 | Human in the loop | 医护端可在运行中提交被试状态／信息更新，携带来源与时间，改变有关任务上下文，保留审计并按策略重分析 | 浏览器已验证说明、版本隔离及 RMS 改窗重分析。冻结模型配方、患者归属和真实医护场景另行验证 |
| F07 | 联网搜索工具 | Agent 在授权范围调用真实搜索，保留来源／时间／查询，故障和无结果分支可验证 | Crossref 的公共主题查询已由 HTTP、MCP 与浏览器实际调用。异常与无结果有独立回归 |
| F08 | report 输出工具 | 可导出具有证据引用、版本和审核状态的报告文件，并验证文件内容与展现 | 已验证真实工具证据的 JSON、HTML、浏览器导出和审核。状态变更后旧报告仍可回读并标记失效 |
| F09 | EEG 身份认证 | 可信登记的声明身份、独立注册／查询记录、冻结模型／阈值；真实同人／异人及未知／未注册情形；Agent 调用证据与失败处理 | 部分完成。I06-B 已接冻结模型、单模板决策和匿名请求，核验六个查询；真实 DeepSeek 经 MCP 验证同人通过与异人拒绝，目标患者联合流程待验收 |

## 结构需求

| ID | 要求 | 验收定义 | 状态 |
|---|---|---|---|
| A01 | LangGraph | 实际执行总控／子任务图并验证持久化、恢复与中断 | I02-A 已有直接执行、子图 checkpoint 和新进程恢复证据 |
| A02 | MCP | 真正可调用工具与状态接口；复用业务核心，验证客户端调用 | I06 SDK 真实 MemOS 与 DeepSeek 任务，I09 SDK 实际搜索及报告生成。I07 封存状态接入同一服务 |
| A03 | ReAct | 观察影响下一动作，动作经过工具执行并反馈；真实模型与脚本控制器分别验证 | I02-B 真实 DeepSeek 总控与局部循环，I03 情绪工具及 I04 经验读取后继续执行当前 EEG 工具均有证据；新增服务／医护／搜索链路仍待验收 |
| A04 | Harness | 管理能力授权、输入校验、预算、超时／重试、隔离、事件与恢复，具备故障验证 | I02-A 工具计数／授权／恢复；I02-B 增加模型累计账本、本地费用预留、动态任务窗口与输出绑定；任意插件强制超时、生产隔离等仍未验证 |
| A05 | Memory 管理系统 | 工作状态、权威协议、实验事件与专业经验分层；可读写、纠正、撤销、限定范围和检索 | I04 已接实际本地 MemOS、事件／候选分层、角色召回、来源核对及反馈纠正；121 项全量通过；召回质量、系统性贡献评估和完整产品集成仍未完成 |

## 扩展路线

保留 I01—I06，新增后续规划入口：

- I06-A／B：真实客户端入口与必需的身份认证；C／D 为可选架构研究。[策略](iterations/I06-extensions/STRATEGY.md)／[流程](iterations/I06-extensions/WORKFLOW.md)
- I07：采集适配与可配置数据存储。[策略](iterations/I07-acquisition-storage/STRATEGY.md)／[流程](iterations/I07-acquisition-storage/WORKFLOW.md)
- I08：医护 Human-in-the-loop 状态事件、运行中更新与可视化 UI。[策略](iterations/I08-clinician-ui/STRATEGY.md)／[流程](iterations/I08-clinician-ui/WORKFLOW.md)
- I09：联网搜索、证据复核与报告导出。[策略](iterations/I09-search-report/STRATEGY.md)／[流程](iterations/I09-search-report/WORKFLOW.md)
- I10：完整用户流程、故障与逐项需求验收。[策略](iterations/I10-system-acceptance/STRATEGY.md)／[流程](iterations/I10-system-acceptance/WORKFLOW.md)

各轮按 STRATEGY.md 与 WORKFLOW.md 实施并保留结果。完整目标要求 F01—F09、A01—A05 均有直接证据，并明确目标患者场景及验证范围。

## 当前直接证据

- [I02-A 结果](iterations/I02-delegation/RESULT.md)：65 项测试与原 CLI 轨迹，支持已标明的运行时基础；包括执行前窗口与协议校验的反例及修复。
- [I02-B 结果](iterations/I02B-model-react/RESULT.md) 与 [实际 receipt 摘要](iterations/I02B-model-react/EVIDENCE.json)：82 项全量测试通过；合成数据上的真实 DeepSeek 运行、动态窗口、工具观察后调整与跨线程协议复用。包含失败首跑，测试驱动审批不冒充真人医护验证。
- [I03 结果](iterations/I03-emotion/RESULT.md) 与 [直接证据](iterations/I03-emotion/EVIDENCE.json)：96 项全量通过，2 条情绪 Agent 流程与独立工具预测一致、1 条 EDF 流程的 64 通道 RMS 一致，跨线程兼容协议复用；是固定工具的集成证据，不是新比赛或泛化评测。
- [I04 结果](iterations/I04-memory/RESULT.md) 与 [证据](iterations/I04-memory/EVIDENCE.json)：真实本地 MemOS、两条记忆 Agent 流程、一次失败首跑和无经验对照，共 49 次 DeepSeek 请求；不构成效果提升结论。候选策略未自动批准，实时医护更新未实现。
- 新增 [回放与存储](iterations/I07-acquisition-storage/RESULT.md)、[医护运行中更新](iterations/I08-clinician-ui/RESULT.md) 及 [联网文献与报告](iterations/I09-search-report/RESULT.md) 的直接证据。实机采集与目标患者端到端验收仍未完成。

新证据见 [I05 对照评测](iterations/I05-evaluation/RESULT.md) 与 [I06 服务和身份工具](iterations/I06-extensions/RESULT.md)。逐项核对见 [完成审计](COMPLETION_AUDIT.md)；医护状态、设备采集、存储与报告条件见 [系统集成契约](SYSTEM_INTEGRATION_PLAN.md)。
