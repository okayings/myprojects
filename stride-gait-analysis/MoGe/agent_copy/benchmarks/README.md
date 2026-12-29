# Stride 记忆检索评测

在 [Stride 项目目录](../../../) 运行以下命令，生成 56 条合成训练记录，使用其中 42 条测试用例比较五种检索策略。

```powershell
python MoGe/agent_copy/benchmarks/build_cases.py
python MoGe/agent_copy/benchmarks/run_benchmark.py --split test --output MoGe/agent_copy/benchmarks/results/offline_test.json
```

评测结果写入 `results/offline_test.json`。使用 [固定场景评测协议](../../../docs/p2_memory_evaluation_protocol.md) 查看时序推理与记忆问答的评分方法。

[公开会话检索评测](../../../docs/p2_public_retrieval_audit.md) 使用 LongMemEval-S 的 500 条会话任务，其中 470 条带有可评分的证据。
