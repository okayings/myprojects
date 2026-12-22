# 语义剑网 · 数据库防火墙管理端

Vue 2、Element UI、Vue Router、Vuex、Axios。支持攻击统计、日志审计、规则管理、SQL 白名单、身份管理及 AI 规则编辑交互。

本地演示（模拟 API）：

```powershell
npm ci
npm run dev:demo
```

访问 http://127.0.0.1:17821/，使用页面中的演示账号入口。模拟 API 使用本地内存数据，不执行真实 SQL 或模型推理。

运行 `npm run dev` 可连接已有真实管理 API。默认目标是 http://127.0.0.1:9999，可在本地设置 `FIREWALL_API_TARGET`。生产构建使用 `npm run build:prod`。部分旧版本管理接口源码尚未取得，当前本地完整演示使用模拟接口。

单元测试使用 `npm run test:unit`，演示构建使用 `npm run build:demo` 和 `npm run serve:demo`。

原 Vue Admin Template 采用 MIT 许可证，见 LICENSE。
