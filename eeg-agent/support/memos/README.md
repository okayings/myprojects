# I04 本地 MemOS 依赖锁

发布包、完整 NPM lock、embedding 文件来源／大小／哈希保存在本目录。实际运行配置及安装文件放在被 Git 忽略的 `.run/i04`，无全局安装。

本轮采用 **NPM 发布包** `@memtensor/memos-local-plugin@2.0.16-beta.1`，不是随时变化的 GitHub main。该发布包声明 Node>=20，与此前查看的同版本开发分支声明不同；实际测试和原生二进制锁使用 Node v24.22.3。`better-sqlite3` 固定 12.10.0。不能把当前 GitHub 同版本目录当作完全相同的制品。

已下载 embedding 共 23,685,172 字节。上游固定提交为 `751bff37182d3f1213fa05d7196b954e230abad9`；Hugging Face resolve 在本机出现 TLS／超时，实际通过 ModelScope 镜像获取，再逐文件核对冻结上游的 Git blob SHA1 或 LFS SHA256／大小，最终 SHA256 见清单。镜像 master 地址本身不被视为版本固定依据。

在项目虚拟环境中，可仅核验当前文件，不下载也不重装：

~~~powershell
$cfg = Get-Content .run/i04/memos.json -Raw | ConvertFrom-Json
& ./.venv/Scripts/python.exe -m scripts.setup_memos --node $cfg.node
~~~

新环境安装命令需填写实际 Node 24.22.3 和 npm-cli.js 路径：

~~~powershell
& ./.venv/Scripts/python.exe -m scripts.setup_memos --node 'C:/path/to/node.exe' --npm-cli 'D:/path/to/npm/bin/npm-cli.js' --root .run/i04 --install
~~~

脚本校验冻结的大小、SHA256 与 NPM integrity；在指定 root 内执行 npm ci --ignore-scripts，然后只调用 SQLite prebuild installer，无编译回退，不修改其他 Agent 的主目录。ONNX 的本地 CPU 推理已在本机实际验证。安装步骤在本轮先逐项执行过，脚本的核验模式已运行；尚未在另一台空白机器上复现一键安装。原生二进制指纹针对当前 Windows x64／Node ABI，不保证跨平台可用。

生成的 memos.json 默认 source_stores 为空；要引用已有运行证据，需要把真实 TaskStore 目录显式加入 source_stores，例如 `.run/i03/live-emotion/delegation`。当前新任务库由运行时注册。复制数据库到别处会改变 source store ID，不能直接声称旧指针仍然有效。

真实 MemOS 检查不调用 DeepSeek，但要求本机已有 I03 工具证据：

~~~powershell
& ./.venv/Scripts/python.exe -m scripts.verify_memos_integration --config .run/i04/memos.json --db-dir .run/i04/live --seed-i03 --output .run/i04/integration-new.json
~~~

每次使用新隔离语料目录；其纠正／批准由测试驱动执行，不代表真实医护人员操作。测试结果中的 expected 用于评测，不写进经验文本或发给 DeepSeek。
