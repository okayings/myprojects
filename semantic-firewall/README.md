# 语义剑网 · 数据库防火墙

语义剑网在 MyBatis 执行 SQL 前拦截请求，结合规则匹配和机器学习分类识别异常语句。管理员通过 Vue 管理端查看攻击统计、审计 SQL 日志并维护检测规则。

## 体验管理端

在本目录运行以下命令，启动使用模拟数据的管理端。

```powershell
cd frontend
npm ci
npm run dev:demo
```

打开 [管理端](http://127.0.0.1:17821/)，选择页面上的演示账号登录。

1. 查看攻击统计，了解异常请求的分布。
2. 进入日志审计，查看具体 SQL 和检测记录。
3. 在规则管理中体验 AI 辅助编辑，进入 SQL 白名单维护放行条目。

## 源码入口

| 模块 | 功能 |
| --- | --- |
| [Vue 管理端](frontend/) | 展示统计、日志、规则与白名单 |
| [SQL 拦截器](database-firewall/src/main/java/edu/hdu/plugin/interceptor/SqlInterceptor.java) | 在数据库访问链路中调用检测逻辑 |
| [Java 检测器](java-detectors/) | 通过 Weka 分类和规则匹配检测 SQL |
| [BERT](ml/kaggle-bert/) · [TextCNN](ml/kaggle-textCNN/) | 对 SQL 文本进行向量化和分类训练 |

Spring Boot 模块通过 [应用配置](database-firewall/src/main/resources/application.yaml) 读取数据库连接参数 `WAF_DB_URL`、`WAF_DB_USERNAME`、`WAF_DB_PASSWORD` 和模型服务密钥 `DASHSCOPE_API_KEY`。
