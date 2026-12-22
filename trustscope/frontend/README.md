# TrustScope · 零信任身份与访问管理前端

Vue 3、Vite、Element Plus、Vue Router、Axios、ECharts。管理员工作台包含安全概览、身份目录和信任策略，用户门户支持持续信任评估、资源访问及 MFA。

## 连接真实 Flask API

```powershell
npm ci
$env:VITE_API_BASE="http://127.0.0.1:5000"
npm run dev
```

真实 API 的启动见上级 README。

## 本地演示

终端一启动 `npm run demo:api`，终端二运行 `npm run dev:demo`。模拟服务使用专门的内存数据及固定演示验证码。

## 测试和构建

```powershell
npm run test:unit
npm run build
```

完整接口契约见 `src/api/`，轮询与访问交互见 `src/composables/`。
