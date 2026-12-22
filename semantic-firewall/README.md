# 语义剑网 数据库 Web 防火墙

SQL 执行链路安全检测与管理原型，结合机器学习分类、规则匹配和 AI 辅助规则生成。

- `frontend/` Vue 2 管理系统，包含日志审计、规则、SQL 白名单、用户管理和本地模拟 API。
- `database-firewall/` 部署版本的 Spring Boot、MyBatis 数据库拦截和规则引擎源码。
- `java-detectors/` Weka、规则、多线程及 Redis 等历史 Java 检测实验源码。
- `ml/` Python 机器学习实验源码与清理输出后的 Jupyter Notebook。

## 管理端演示

```powershell
cd frontend
npm ci
npm run dev:demo
```

真实接口及构建方法详见 [前端说明](frontend/README.md)。Spring Boot 数据库拦截模块依赖 Java/Maven、WekaMLA、数据库和模型资源；按自身环境配置。Spring Boot 数据库与模型服务配置读取 WAF_DB_URL、WAF_DB_USERNAME、WAF_DB_PASSWORD、DASHSCOPE_API_KEY。旧 Java 示例的 jdbc.properties 需填写本地数据库连接参数。旧版 Spring Boot 管理端仅找到已构建 JAR，未发现完整对应管理 API 源工程，这份仓库保留可取得的检测核心源代码及前端。训练模型、原始数据集、数据库配置密码和构建产物需由环境另行提供。
