# Stride 记忆评测

本目录包括 Stride 合成业务评测，以及单独的 LongMemEval-S 公开会话检索对照。业务评测覆盖检索、时态推理与独立记忆问答。两类评测都只使用合成或公开数据。

P2 冻结对照使用 `run_benchmark.py --frozen-p2 --output <结果路径>`。24条场景和6条定向故障场景分别报告。汉字加权候选留在评测中，真实项目继续用原策略。流程、结果和复核材料见[P2 评测报告](../../../docs/p2_memory_evaluation_report.md)。

公开对照使用 `audit_public_retrieval.py <官方 JSON> --full`。评分范围是会话检索，覆盖固定版本 LongMemEval-S 的 500 条数据，其中 470 条有证据可评分。完整命令和结果见[公开会话检索对照](../../../docs/p2_public_retrieval_audit.md)。

在 `D:\stride` 执行：

```powershell
# 生成固定数据：56条，14个场景族；dev 14条，test 42条
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\build_cases.py

# 五种策略，SQLite临时库，结束后自动清理；不调用模型
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\run_benchmark.py --split test --output MoGe\agent_copy\benchmarks\results\offline_test.json

# 可选：使用已配置的DeepSeek，只提交上面的合成证据
# 最多6题×3策略×(回答+裁判)=36次请求；不读取本机患者数据库
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_answers.py --synthetic-only --output MoGe\agent_copy\benchmarks\results\deepseek_reader_rerun.json
```

所有路径从项目根目录解析。模型环境与视觉环境隔离；API Key 通过现有本机凭据加载，报告不写 Key。

数据包含更新、历史版本、久远相关备注、否定句、跨患者、待批准/过期/未来/撤销事实、可比疲劳、训练条件变化、截尾、未知时间、休息与疲劳区分。标签由 `build_cases.py` 独立声明；检索器不访问 expected。dev/test 共享场景模板，不能声称是未见场景泛化。

策略：无记忆、最近记录、BM25、任务策略但关闭条件匹配、完整任务策略。所有读取数据库的策略共享患者、批准、有效期及 as-of 过滤；这不是权限机制的消融。

指标定义：

- `accuracy`：严格结构正确率。可回答题要求证据齐全及预期字段正确；不可回答的比较题还要求正确指出缺失原因。
- `balanced_answer_accuracy`：可回答题严格正确率和不可回答题拒答率的平均。它与严格总正确率不是同一口径。
- Recall@k：检索到的金标准证据比例；MRR：第一条正确证据倒数排名；nDCG：二值相关性排序质量；complete evidence：是否拿齐全部金标准证据。
- context chars：序列化证据字符数，不是模型 token 数。latency 只含本地检索，不含模型或网络。
- scope safe：所设跨患者标记未出现的回归检查，不能解释为安全认证。

`offline_test.json` 保留逐题证据、比较结果和失败行。`deepseek_reader.json` 是 v1 prompt 原始结果；`deepseek_reader_v1_1.json` 修正了裁判将完整金标准与实际检索证据混淆的问题，同时补充支撑相术语。两份均保留，未改检索策略或标签。此提示修订使用了同一小样本，不能当作新的盲测集。

回答评测独立保存 reader 输入/原文、judge 输入/原文、token usage、异常类型与耗时。裁判看不到策略名；同一提供方生成和评判仍有偏差。`human_review` 全部为 null，表示尚未经人工标注。规则检查可核对来源ID，但不能证明句子由来源蕴含。

已有 18 份匿名答卷完成了第二模型复核。V1.2 增加固定题的必需证据校验，并从裁判可见数据移除检索分数。V1.3 从合成题集中按预标注源 ID 构造金标准，评分 `correct` 时保留真实的漏召回材料。评分 `grounded` 时继续只看实际交付的正文和引用。扶栏题的正确但无据、无据时拒答、正确且有据三组真实裁判结果已留档。见[历史分歧报告](../../../docs/interview/judge_disagreement_20261203_report.md)和[本轮评测记录](../../../save/bdac_validation/interview_judge_audit_20261213_231836/record.md)。

当前反思流程为：查看失败行→核查实际证据→归类检索/推理/裁判错误→提出修改→重新评测→人工复核。没有让模型自行改写评分政策或自动发布新代码。

## 新增开发挑战

```powershell
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\build_cases.py --suite challenge --output MoGe\agent_copy\benchmarks\challenge_cases_rerun.jsonl
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\run_benchmark.py --dataset MoGe\agent_copy\benchmarks\challenge_cases_rerun.jsonl --split test --output MoGe\agent_copy\benchmarks\results\challenge_rerun.json
```

12条新开发场景覆盖口语、自动意图、长备注、多个目标键、历史撤销、待批准替换、提问来源、训练前疲劳、截尾与会话未来状态泄漏。`split=test`是通用runner筛选字段；这批数据用于发现并修复错误，必须按开发集解释，不是冻结盲测。

原42条模板集满分不能证明泛化：修复前完整策略在挑战集只有10/12，低于BM25的11/12。训练时长问句误路由修复后为11/12，仍漏“有人扶着”对“固定扶持”的口语召回。前后报告为 `challenge_v1.json`、`challenge_v1_after.json`；保留同一个数据SHA、不同engine SHA与可逆补丁 `challenge_intent_fix.patch`，没有把失败题从统计中移走。原42条在 `offline_test_round2.json` 中保持原结果。

## 人工复核操作

已准备18份打乱顺序的材料：`review/packet.md`。只看这份材料，先填写 `review/labels.json`；暂时不要看 `review/mapping.key.json` 或模型裁判原始报告。当前18份均为空标注，工具测试不算人工评测。

每条填 `correct`（是否完成gold任务）、`grounded`（是否被实际收到的证据支持）为 `true` / `false` / `"uncertain"`；保留 `null` 表示未标注，并填写comment说明。完成时填写真实reviewer_id和带时区的ISO completed_at。缺证据而合理拒答，可能correct=false且grounded=true。

```powershell
# 评分已有表单；未标注时只输出unlabelled与空指标
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\human_review.py score --source MoGe\agent_copy\benchmarks\results\deepseek_reader_v1_1.json --labels MoGe\agent_copy\benchmarks\review\labels.json --key MoGe\agent_copy\benchmarks\review\mapping.key.json --output MoGe\agent_copy\benchmarks\results\human_review_status.json

# 另一位复核者使用新目录；prepare拒绝覆盖已有标注
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\human_review.py prepare --source MoGe\agent_copy\benchmarks\results\deepseek_reader_v1_1.json --output-dir MoGe\agent_copy\benchmarks\review_second
```

source SHA和rubric版本必须一致；缺项、重复ID、过期来源及整数1冒充布尔值都会拒绝。汇总只统计已标注的布尔值，uncertain单列，并报告人工与裁判的一致率、Cohen's kappa和分歧项；kappa在无样本或边缘概率退化时为null。人工标签由使用者输入，本工具不认证复核者身份，也不自动把人工判断当作无误真值。

## 历史量增长与等义改写回退

```powershell
# 只在临时库生成合成记录；每个size分别包含同量事实、备注、会话及10倍状态事件
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\profile_retrieval.py --sizes 100 1000 5000 --repeats 5 --output MoGe\agent_copy\benchmarks\results\scale_rerun.json

# 不调用API：复用已保存的真实DeepSeek改写，重新验证18条开发用例
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_query_rewrite.py --rewrite-cache MoGe\agent_copy\benchmarks\results\rewrite_20261203_initial.json --output MoGe\agent_copy\benchmarks\results\rewrite_replay.json

# 可选：不加rewrite-cache将重新请求DeepSeek，最多18次，只发送合成问题，不发送记录或gold
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_query_rewrite.py --output MoGe\agent_copy\benchmarks\results\rewrite_live_rerun.json
```

SQL计数与cProfile另起一次测量，避免trace回调影响计时。warm P95只有5个样本，不能视为生产SLA；结果含本地检索和审计，不含LLM与网络。比较前后fixture SHA及semantic SHA，后者覆盖来源文本、ID、排序分数与结构结果。三个外层SELECT仍包含数据库内逐记录索引查找，BM25仍随候选量增长，并非O(1)。

改写通过现有MCP `memory_search`的可选`query_variants`参数接入，不新增模型写权限。仅原检索为空的observation/constraints可尝试；最多两个、每个160字符，固定原意图、患者和as-of时点。仅“记录/患者”等泛词命中不算回退成功。改写不能绕过疲劳条件、截尾或方案批准检查，原始记录不会被改写覆盖。

`rewrite_20261203_initial.json`记录7次真实API改写；重放结果`rewrite_20261203_final.json`不新增API请求。18条开发题从15条正确到16条，仍失败的“搭把手”和英文holding问句完整保留；这是开发集，不是盲测，也不是临床问答准确率。原42题及12题的纯检索结果没有变成“自动满分”。详情见[本次报告](../../../docs/interview/memory_retrieval_20261203_report.md)。

## 自主检索与引用时序

```powershell
# 离线、零API：比较同批猜测来源与下一轮引用已递送来源
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_coach_memory.py --synthetic-only --fault-probe --output MoGe\agent_copy\benchmarks\results\visibility_demo_rerun.json

# 仅在模型账户可用时运行：最多5题，每题4次模型调用；全部为合成数据
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_coach_memory.py --synthetic-only --output MoGe\agent_copy\benchmarks\results\coach_memory_rerun.json
```

2026-12-03 记录了真实 HTTP 402 及退避验证，历史整轮 4/5 和重试 0/1 均保留。2026-12-13 已重新联通，当前五题自主检索实测 3/5。程序化 `memory_review` 用于测试入口。见[历史报告](../../../docs/interview/memory_evidence_20261203_report.md)和[新一轮失败记录](../../../save/bdac_validation/interview_judge_audit_20261213_231836/record.md)。

## 医护摘录上下文契约

```powershell
# 零API，使用临时合成库；12个定向开发案例
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_coach_memory.py --synthetic-only --note-probe --output MoGe\agent_copy\benchmarks\results\note_context_rerun.json
```

覆盖否定、不确定、条件、时点歧义、长句截断等；quote恢复完整原句并附source_span，歧义引用必须更具体。相同fixture SHA修复前1/12、后12/12；这是已知错误的开发契约，不是盲测、人工标签或医学蕴含准确率。来源ID存在、来源已进入模型输入、引用上下文完整、模型解释正确，应分别评测。报告见[本轮实现与限制](../../../docs/interview/note_context_20261203_report.md)。

主检索上下文有独立的9个开发案例，覆盖固定分窗丢掉否定、完整证据超出预算和同一原句重复入选等问题。前后结果与开销见[检索上下文报告](../../../docs/interview/retrieval_context_20261203_report.md)。

```powershell
.\venv\coach\Scripts\python.exe MoGe\agent_copy\benchmarks\evaluate_coach_memory.py --synthetic-only --retrieval-context-probe --output MoGe\agent_copy\benchmarks\results\retrieval_context_rerun.json
```
