# LianCode

面向本地项目的 Python 编程助手。桌面工作台使用 Tauri 2、React 和 TypeScript。Python 负责执行和本地数据，对话和事件保存在 SQLite。

## 启动

在 Windows 上，如果 `desktop/src-tauri/target/release/liancode-desktop.exe` 已构建，在项目根目录运行 `uv run --no-sync python -m liancode.desktop` 即可。首次从源码构建需准备 Python 3.11 或更新版本、uv、Node.js、Rust MSVC 工具链、Microsoft C++ Build Tools 和 WebView2。

```powershell
uv sync --locked --default-index https://pypi.org/simple
npm --prefix desktop ci
uv run --no-sync python -m liancode.desktop
```

启动命令会打开 Tauri 桌面窗口并启动 Python 本机服务。Windows 继续使用 `%LOCALAPPDATA%\LianCode\liancode.db` 和系统凭据库，已有的项目、模型配置和对话可直接读取。通过 `--database <路径>` 指定其他数据库。

在「设置 → 模型供应商」添加连接。选择预设、填入 API Key，再拉取和选择模型。将所需模型移到列表第一行可设为该供应商的默认模型。选择「测试与计价模型」后，可发送最小推理请求，并为该模型设置输入单价、输出单价、币种和计价单位。尚无模型时可测试网络。「连接测试」报告 DNS、TLS 和 HTTP 结果。供应商保存在 `~/.harness/providers.json`，密钥保存在系统凭据库。DeepSeek 预设默认直连，其他连接可选择跟随系统或自定义代理。

可在项目中开始对话，也可直接使用「自由对话」。发送第一条消息时生成标题。项目及其来源和对话归属保存在 `~/.harness/workspace.json`。使用项目或对话行的右键菜单可管理来源、改名、移动或删除。附加项目源会出现在模型上下文中，文件工具仍使用项目的主目录。

已有任务也可以通过本机会话服务在 Ink 终端继续，见 [终端启动步骤](tui/README.md#运行终端界面)。

## 工作台

- Agent 按当前需求检索项目记忆并读取项目根目录的 `AGENTS.md`。旧版项目记忆在打开数据库时自动迁移。
- 长会话达到上下文阈值时，Agent 请求当前模型生成摘要并保存检查点。重开任务会恢复摘要和近期消息，任务原始对话仍可查看。摘要调用会计入任务用量。
- 模型设置可配置临时故障重试次数与自动备用模型。模型输出中断时，对话保留已生成的文本，可在界面继续或重试。
- 副作用操作走审批。适用的本地文件操作可以选择本轮同文件同类批准。主对话显示当前动作，`Ctrl+T` 打开实时工具详情。「查看全部工具调用」可回看历史，右侧详情也包含文件差异、检查和用量。
- 设置顶部可切换浅色、暖色和深色。按 `Ctrl+B` 收起或展开侧栏。
- 输入区可以为当前对话切换下一轮使用的模型。选择按对话保存，历史答复保留原模型标识。输入区下方显示最近一次请求的上下文占用和缓存命中率，供应商未返回缓存统计时显示「未报告」。
- 从工作台右上角可打开新窗口。每个窗口在输入区选择权限档位，新窗口默认「请求批准」。档位随请求提交，已在执行的请求按其启动时的档位处理。
  - 「请求批准」按常规流程询问，适用时可选择本轮同文件同类批准。
  - 「帮我批准」自动批准符合现有权限规则的工作区本地文件操作，命令和外部工具仍按常规审批。
  - 「完全访问权限」自动通过符合规则的常规工具审批。项目的拒绝、每次询问和禁止操作继续生效。
- 输入区的「可用指令」可插入 `/skill 名称`、`/agent 名称` 和目标管理指令，再继续编辑。侧栏可打开扩展、项目记忆、工具目录、工具结果和自动化面板。
- 扩展面板可管理 Skill、MCP 和子代理。工具目录可设置项目权限并通过常规审批调用工具。自动化面板使用既有任务和计划记录，工作台启动时会执行已到期且配置了模型的定时任务。
- 工具目录包括 `web_search`、`fetch_url`、`todo_write`、`diff_preview` 和 `run_tests`。联网搜索读取环境变量 `LIANCODE_SEARXNG_URL`，所连 SearXNG 需要启用 JSON 输出。测试工具先展示检测到的命令；可以只批准本次，也可以记住批准。Node 项目使用相同包管理器和相同测试声明时可以复用，Python 记忆按测试目录保存。
- 有审批入口的执行在任务开始时采集项目 Diff 基线，范围排除版本库元数据、常见依赖缓存和符号链接。文本 Diff 使用 UTF-8。大于 1 MiB 的文件按内容摘要比较并显示变更类型。
- 桌面会话的代码快照可从有文件变更的回复旁打开。Git 项目采集已跟踪文件和未被忽略的文件。预览会列出新增、修改和删除的文件。如果目标文件在该轮之后有变动，整个回滚会保留原状。快照以压缩文件保存在应用数据库旁的本地目录。

## 项目结构

```text
LianCode/
├── desktop/
│   ├── src/                 React 工作台、会话与执行详情、设置和各功能面板
│   ├── src-tauri/           Rust 原生宿主、窗口管理和 Python 服务进程
│   └── test/                桌面前端测试
├── tui/
│   ├── src/                 Ink 终端界面和本机会话客户端
│   └── test/                终端交互与会话协议测试
├── liancode/
│   ├── desktop.py           桌面启动入口，保留旧 PySide6 界面代码
│   ├── tauri_launcher.py    启动已构建的 Tauri 程序或开发模式
│   ├── agent/               Agent Loop、模型适配、会话传输、桌面桥接和恢复
│   ├── tools/               工具注册、参数校验、权限、命令、Git 和 Diff
│   ├── extensions/         Skill 索引和加载、MCP 工具发现和调用
│   ├── memory/              项目规则、项目记忆和会话压缩
│   ├── orchestration/       会话待办、项目任务依赖、工作流和目标
│   ├── collaboration/       后台命令、Cron、团队、任务租约和 Git 工作树
│   ├── storage.py           SQLite 会话、执行事件、设置和检查点
│   └── ui/                  旧 PySide6 界面的面板和主题
├── tests/                   Python 核心、桥接、工具和 Harness 集成测试
├── docs/                    使用文档、设计规格和实施计划
├── .gitignore               Git 忽略规则
├── LianCode 项目开发书.md      产品设计稿
├── README.md                启动、使用与架构说明
├── pyproject.toml           Python 依赖和启动入口
└── uv.lock                  Python 依赖锁文件
```

## 功能模块调用关系

### 桌面和终端入口

- **桌面端**由 `liancode.desktop` 调用 `tauri_launcher.py` 拉起 Tauri。Rust 宿主启动 [Python 会话服务](liancode/agent/sidecar.py) 的桌面模式。React 通过 `desktop_request` 把提交、审批和停止等操作交给 Rust，再由 Rust 经带令牌认证的本机 TCP 连接转发给 [桌面桥接](liancode/agent/desktop_bridge.py)。会话快照和增量事件经 Tauri Channel 推送。Rust 检测到 Sidecar 退出或心跳持续失败时会退避重启，界面重连后从最后收到的事件序号补齐。
- **终端端**由 [Ink 会话客户端](tui/src/session.ts) 直接连接单独启动的 Python 会话服务，通过相同的本机协议列出和继续已有会话。两种模式都由 [会话传输层](liancode/agent/transport.py) 管理运行、审批和事件回读，并通过 `sidecar.py` 调用同一个 Python Agent 核心。同一个数据库由一个会话服务持有写入锁。
- **桌面管理操作**在桥接层直接分派。项目和对话导航走 `desktop_workspace.py`，供应商走 `providers.py`，扩展和记忆管理走 `desktop_extensions.py`，工具目录和自动化面板走 `desktop_tools.py`。从工具目录发起的直接调用进入同一套工具执行和审批流程。到期计划由 `desktop_cron.py` 检查并提交执行。

### 一轮任务如何执行

1. `sidecar.py` 根据任务选择模型连接，从系统凭据库读取密钥，然后调用 [Agent.run](liancode/agent/runtime.py)。Agent 从 SQLite 读取历史，由 `memory/` 组装项目规则、相关记忆和会话上下文，并从 `extensions/` 加载适用的 Skill、注册已启用的 MCP 工具。
2. Agent Loop 通过 [模型适配层](liancode/agent/model.py) 请求模型。模型返回工具调用时，Agent 交给 [工具注册表](liancode/tools/registry.py) 校验参数、判定权限并执行。需要审批时，会话服务把请求交给当前客户端，结果经注册表回到 Agent 并进入下一次模型请求。
3. [Capabilities](liancode/agent/capabilities.py) 将 `orchestration/` 和 `collaboration/` 接入主循环。前者处理待办、任务依赖、工作流和目标，后者处理后台命令、计划、团队和工作树。工作流节点、配置的子代理和领取项目任务的团队成员都可复用 Agent Loop，各自使用对应的上下文和工具范围。
4. [Store](liancode/storage.py) 保存消息、运行状态、工具回执、用量事件和检查点。会话服务从这些记录向客户端提供快照和增量事件，服务重启时由 [恢复模块](liancode/agent/recovery.py) 核对未完成的执行。

日常使用见 [任务与自动化](docs/任务与自动化.md)，产品范围见 [LianCode 项目开发书](LianCode%20项目开发书.md)。

```powershell
uv run --no-sync python -m unittest discover -s tests -v
```

测试使用可控的模型响应和本机 MCP 服务。真实模型连接可从工作台使用自己的配置测试。
