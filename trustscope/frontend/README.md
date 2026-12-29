# TrustScope · 管理工作台与用户门户

[本地演示](../README.md) 使用内存数据和固定演示验证码。管理员查看安全概览、身份目录和信任策略，用户查看信任状态、申请资源访问并完成多因素验证。

## 连接 Flask 服务

在本目录执行以下命令，打开 [用户登录页](http://127.0.0.1:17820/)。

```powershell
npm ci
$env:VITE_API_BASE="http://127.0.0.1:5000"
npm run dev
```

[接口定义](src/api/) · [状态轮询与访问交互](src/composables/)

运行 `npm run test:unit` 执行单元测试，运行 `npm run build` 构建前端。
