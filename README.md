# 项目作品集

四个项目涵盖康复训练、脑电分析、身份访问控制和数据库安全。点击项目名称查看演示步骤，点击源码入口查看核心实现。

| 项目 | 主要功能 | 使用效果 | 源码入口 |
| --- | --- | --- | --- |
| [Stride · 步态分析与康复训练](stride-gait-analysis/) | 从视频提取步态周期，结合训练反馈跟踪疲劳变化 | 查看左右脚支撑与摆动时间，比较历次训练，审核下次训练时长建议 | [训练界面](stride-gait-analysis/MoGe/agent_copy/UIAgent.py) |
| [EEGAgent · 脑电分析工作台](eeg-agent/) | 编排脑电采集、情绪识别和身份核验任务 | 在同一工作台跟踪任务进度、查看分析结果和历史记录 | [工作台](eeg-agent/eeg_memory/web_ui.py) |
| [TrustScope · 零信任访问控制](trustscope/) | 结合设备状态和用户行为动态评估访问风险 | 用户按策略完成验证，管理员追踪资源访问和审计记录 | [信任评估](trustscope/backend/trust.py) |
| [语义剑网 · 数据库防火墙](semantic-firewall/) | 在 SQL 执行前进行规则匹配和机器学习分类 | 查看攻击统计、SQL 日志和命中规则并维护白名单 | [SQL 拦截器](semantic-firewall/database-firewall/src/main/java/edu/hdu/plugin/interceptor/SqlInterceptor.java) |
