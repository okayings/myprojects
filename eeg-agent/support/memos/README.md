# MemOS · 长期记忆服务

[安装脚本](../../scripts/setup_memos.py) 校验依赖版本和嵌入模型文件，生成本地配置 `.run/i04/memos.json`。工作台通过该配置注册任务库，检索历史任务证据。

## 安装与校验

在 EEGAgent 项目目录使用 Windows x64、Node.js 24.22.3 和 Python 虚拟环境。将命令中的路径替换为本机 Node.js 与 npm 的安装位置。

```powershell
& ./.venv/Scripts/python.exe -m scripts.setup_memos --node 'C:/path/to/node.exe' --npm-cli 'D:/path/to/npm/bin/npm-cli.js' --root .run/i04 --install
$cfg = Get-Content .run/i04/memos.json -Raw | ConvertFrom-Json
& ./.venv/Scripts/python.exe -m scripts.setup_memos --node $cfg.node
```

依赖锁固定 `@memtensor/memos-local-plugin@2.0.16-beta.1` 和 `better-sqlite3@12.10.0`。在 `source_stores` 中登记已有 TaskStore 的原始目录，保留历史证据引用。

## 集成验证

使用已登记的任务证据和独立的测试目录运行验证，结果写入 JSON 文件。

```powershell
& ./.venv/Scripts/python.exe -m scripts.verify_memos_integration --config .run/i04/memos.json --db-dir .run/i04/live --seed-i03 --output .run/i04/integration-new.json
```
