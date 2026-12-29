# 语义剑网 · 数据库防火墙管理端

Vue 2 与 Element UI 提供攻击统计、日志审计、规则编辑、SQL 白名单和身份管理界面。

## 启动演示

```powershell
npm ci
npm run dev:demo
```

打开 [管理端](http://127.0.0.1:17821/)，使用演示账号登录。模拟接口在内存中保存本次演示的规则和白名单变更。

| 命令 | 用途 |
| --- | --- |
| `npm run dev` | 连接管理 API，默认地址为 `http://127.0.0.1:9999`，通过 `FIREWALL_API_TARGET` 设置 |
| `npm run test:unit` | 运行单元测试 |
| `npm run build:demo` 和 `npm run serve:demo` | 构建并预览演示版 |
| `npm run build:prod` | 构建生产版 |

Vue Admin Template 使用 [MIT 许可证](LICENSE)。
