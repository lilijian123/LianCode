# LianCode

在本地工作区处理编程和办公任务的助手。桌面工作台使用 Tauri 2、React 和 TypeScript。Python 负责执行和本地数据，对话和事件保存在 SQLite。

## 启动

已安装时，从开始菜单或「应用程序」打开 LianCode。Windows 本地构建后，也可从 `desktop/src-tauri/target/release/` 启动 `liancode-desktop.exe`，直启时一起保留同目录的 `python/` 运行时。

从源码开发时，在项目根目录执行以下命令。需要 Python 3.11+、uv、Node.js 22.12+ 和对应平台的 Tauri 构建工具。Windows 构建环境通常使用 Rust MSVC、Microsoft C++ Build Tools 和 WebView2。

```powershell
uv sync --locked --default-index https://pypi.org/simple
npm --prefix desktop ci
uv run --no-sync python -m liancode.desktop
```

启动命令优先使用已有 Release EXE，否则进入 Tauri 开发模式。开发启动会把当前 Python 环境交给 Tauri。需要始终运行前端开发服务器时，用 `npm --prefix desktop run tauri -- dev`。Windows 默认使用 `%LOCALAPPDATA%\LianCode\liancode.db` 和系统凭据库。通过 `uv run --no-sync python -m liancode.desktop --database <路径>` 可指定另一数据库。

在「设置 → 模型与供应商」选择预设、填写 API Key。保存后尝试拉取模型，打开「管理模型」即可启用多个模型，也可批量补充模型 ID。设置列表首项为该供应商的默认模型。每个模型可单独设置能力、上下文、单价、重试和备用模型。「连接测试」显示 DNS、TLS 和 HTTP 诊断。供应商保存在 `~/.harness/providers.json`，密钥保存在系统凭据库。读取工作区时会迁移旧版连接并保留历史会话和定时任务使用的连接别名。

首次启动可跟随两步引导，先选预设、填写 API Key 并测试推理，再打开本地项目或开启自由对话。模型列表和输入框可查看 Tool Calling、Vision、Reasoning、上下文上限及已配置单价。供应商目录未提供能力信息时显示「未知」，可在模型设置中手动声明。

输入区显示当前会话的累计费用估算，按币种分别汇总，缺少用量或单价时标记为部分估算。可在「设置 → 扩展与自动化」的「任务提醒」配置累计费用和主 Agent 请求轮次提醒，达到阈值后任务仍可继续运行。

新建页按项目或自由对话展示三个常用任务。其余模板在「更多模板」或命令面板中。模板只填入草稿，不会自动发送；保留模板开头时，自动标题使用任务名，手写消息仍取首行前 40 个字符。

- 切换成功后才打开目标对话；保存失败时可在原处重试。每个项目的新对话和各条已有对话分别保留文字、附件和所选模型。未发送的草稿只在当前窗口内存中，关闭窗口后不恢复。
- 从自由对话「绑定项目」会把草稿移到项目的新对话，不移动已发消息。目标已有草稿或原草稿含会话引用时，两份草稿各留原处。
- 右键项目或对话可管理来源、改名、移动或删除。项目、附加源和对话归属保存在 `~/.harness/workspace.json`。附加源用于提供上下文，文件工具从主目录解析路径。底栏可查看主目录和附加源数量。

已有任务也可以通过本机会话服务在 Ink 终端继续，见 [终端启动步骤](tui/README.md#运行终端界面)。

## 用同一份资料做报告和演示

选择支持工具调用的模型。在项目或自由对话中点击「撰写 Word 文档」「制作 PPT」或「一稿两用」，也可以用 Ctrl+K 查找。模板只填草稿，不会发送。添加材料、文件名和页数后再发送，例如：

> 阅读角上周借出 32 本书，本周借出 38 本。下周三复核记录，周五更新推荐书目。请在“周报”目录新建阅读角周报.docx 和阅读角周报.pptx。Word 列出两周对比表和待办。PPT 共 3 页（含封面），用可编辑柱状图对比借阅量，最后一页说明下周安排，给内容页添加讲者备注。

- 在「请求批准」模式下逐个确认文件和内容预览，长文只展示片段。已有同名文件不会被覆盖，请改名或另存新版本。工具目录也能直接调用 `create_docx` 和 `create_pptx`，有可修改的示例参数。
- 点击文件卡片预览、复制路径或用默认应用打开。「引用正文到草稿」仅附加已预览的完整正文（最多 64 KiB），不附带原件，也不会自动发送。
- 项目文件保存到主目录下，自由对话使用独立的 `~/.harness/free-chats/<会话目录>/`。生成和预览不需要安装 Office；打开原件需要关联本地办公软件。
- Word 使用 A4 版面，支持章节、正文、列表、表格和页码。PPT 使用 16:9 版面，自动生成一页封面，另支持 1 至 40 个内容页、讲者备注及单系列柱状图。图表接受 2 至 5 个分类，每个数值介于 0 和 999999，图表页最多 3 条要点。图表随文件保存可编辑的工作簿。
- 项目中可用 `@` 引用现有 `.docx`、`.pptx`，或让助手用 `read_file` 分段读取。正文提取不还原版式、图片、批注、演讲备注和嵌入对象，不打开外部链接。只读取有限的正文 XML（文件上限 24 MiB，读取的 XML 合计上限 5 MiB）。引用的内容会随请求发送给所选模型，请先确认资料可用。
- 内置办公工具只新建 `.docx`、`.pptx`，不接受外部模板，不编辑原件，也不生成旧式 `.doc`、`.ppt` 或带宏文件。可先读取旧稿正文，再按新文件名生成修订稿。

## 安装包

- **Windows x64**：双击 `*-setup.exe`（NSIS）或 `*.msi`，安装后从开始菜单打开 LianCode。安装程序会在缺少 WebView2 时启动其安装流程，此时需要联网。
- **macOS**：下载与处理器对应的 `*.dmg`（Apple Silicon 或 Intel），打开后将 LianCode 拖到「应用程序」。对外分发使用 Developer ID 签名并通过 Apple 公证的包。

安装包内含 Python 3.13 和锁定的 Sidecar 依赖。用户无需安装 Python、uv、Node.js、Rust 或 C++ Build Tools。Git 状态和 VS Code 联动仍使用本机的 Git 和编辑器。

Windows 原生通知点击唤醒依赖安装程序注册的 `liancode://` 协议。使用安装版验证通知和点击行为，直启 EXE 可用于检查工作台、内置 Sidecar 和任务栏注意力请求。

### 从源码打包

在对应系统和架构上，构建机需准备 [Tauri 的平台构建依赖](https://v2.tauri.app/start/prerequisites/)、Node.js 22.12+ 和 uv。Windows 使用 Rust MSVC 工具链，MSI 额外要求启用 Windows 的 VBSCRIPT 功能。macOS 安装 Xcode 命令行工具。

```sh
npm --prefix desktop ci
npm --prefix desktop run package:desktop
```

脚本准备 uv 管理的便携 Python，根据 `uv.lock` 安装运行依赖，构建当前源码的 wheel，并运行 Sidecar 启动检查。常规开发启动无需准备嵌入式运行时。安装包位于 `desktop/src-tauri/target/release/bundle/`。只准备并检查运行时可用 `npm --prefix desktop run package:desktop -- --runtime-only`。

[Desktop packages](.github/workflows/desktop-packages.yml) 可手动运行，也会在推送 `v*` 标签时构建 Windows 和两种 macOS 架构。下载对应 Job 的 Artifact 即可取得安装包。macOS 发布时配置 `APPLE_CERTIFICATE`、`APPLE_CERTIFICATE_PASSWORD` 和 `APPLE_SIGNING_IDENTITY`，以及用于公证的 `APPLE_ID`、`APPLE_PASSWORD` 和 `APPLE_TEAM_ID`。本地构建可使用钥匙串里的 Developer ID 证书并设置同名签名与公证环境变量。未配置证书时生成用于本地测试的临时签名包。见 [Tauri macOS 签名说明](https://v2.tauri.app/distribute/sign/macos/)。

## 工作台

- Agent 按当前需求检索项目记忆并读取项目根目录的 `AGENTS.md`。旧版项目记忆在打开数据库时自动迁移。
- 「记忆」面板同时列出 SQLite 记录和经批准保存到 `.harness/memory/` 的项目文件。SQLite 记录可编辑、停用或固定，文件记录只读，两类记忆不互相迁移。关闭项目记忆后仍可管理记录，但模型不再召回；损坏或检测到含凭据的记录会被跳过。
- 点击底部上下文环形仪表，查看系统与规则、项目记忆、对话历史、工具输出及剩余空间的估算，并可立即压缩。每次请求按实际使用的模型、消息和工具说明估算输入，并预留回复空间。关闭工具调用后不计工具说明，切换备用模型会按新的窗口重选历史。图片按每张 1,024 个 Token 估算，供应商返回用量后以其读数为准。达到配置阈值会触发自动压缩，摘要保存为检查点并计入用量，原始消息仍可查看。
- 模型设置可配置临时故障重试次数与自动备用模型。模型输出中断时，对话保留已生成的文本，可在界面继续或重试。
- 副作用操作走审批。适用的本地文件操作可以选择本轮同文件同类批准。主对话显示当前动作，`Ctrl+T` 打开实时工具详情。「查看全部工具调用」可回看历史，右侧详情也包含文件差异、检查和用量。
- `Ctrl/Cmd+,` 打开双栏设置，在「通用与外观」切换浅色、暖色或深色。按 `Ctrl+B` 收起或展开侧栏。
- 工作台右上角可打开「项目文件树」。文件标记区分 Git 修改 `M`、暂存新增 `A`、删除 `D`、未跟踪 `U` 及本轮 Agent 改动。点击文件可查看带变更高亮的只读预览，并用 VS Code 或系统默认文本编辑器打开。树会随本轮文件变更刷新，也可手动刷新外部改动。
- `Ctrl+K`（macOS 为 `Cmd+K`）打开命令面板，可搜索项目、对话、模型、权限和已启用的 Skill。用 `Tab` / `Shift+Tab` 在面板内移动，按 `Esc` 关闭并返回原焦点。输入框在光标位于首行或末行时，可用 `↑ / ↓` 浏览本会话的发送历史。按 `Esc` 先关闭打开的弹层，运行中再按可停止生成。
- 模型选择器按供应商分组，组内按模型 ID 的数字片段降序排列，模型总数超过六个时可搜索。选择用于该对话的下一轮，历史答复保留原模型标识。底部同时显示上下文占用、缓存命中率和累计费用估算，缺报读数以破折号或详情中的缺报说明显示。
- 在输入区选择当前窗口的权限档位。新窗口默认「请求批准」，可在「设置 → 通用与外观」中更改。排队消息按发送时的档位执行，运行中切换档位或补充说明不会改变当前任务的权限。
  - 「请求批准」按常规流程询问，适用时可选择本轮同文件同类批准。
  - 「帮我批准」自动批准符合规则的工作区文件修改，命令、测试和外部工具仍按常规审批。
  - 「完全访问权限」允许 Agent 自主修改文件，以当前系统账户执行前台和后台命令、项目测试、临时 Python 验证脚本及重试。自动执行不会写入长期测试授权。项目的「拒绝」「每次询问」、禁用工具和禁止操作继续生效。
- 输入 `/` 可选择 `/doctor`、`/compact`、`/clear`，也可插入 `/skill 名称`、`/agent 名称` 和目标管理指令。`/doctor` 将无需模型推理的本地体检结果写入对话卡片，`/compact` 保存摘要检查点，`/clear` 经确认后开启同一项目或自由对话范围内的新草稿，保留旧会话。
- 输入 `@` 可按相对路径引用文件或目录，也可附加 Git Diff 和本对话的近期终端或测试输出。可以把 UTF-8 文本文件拖进输入区，或在模型设置中启用图片输入后粘贴截图。引用和附件随本轮请求发送。
- 文件审批会预览增删差异，命令审批会显示工作目录、完整命令和风险。使用「拒绝并给出修改意见」可把反馈交给 Agent 继续本轮。
- 模型提供的思考输出默认折叠，展开后可实时查看。代码块可复制，并可打开带相对路径标记的工作区文件。编辑历史消息或重新生成会创建新分支，助手回复也可直接作为分支起点。
- Agent 运行时可以继续输入。回车将文字加入下一轮，「转向」会在下一个工具边界应用补充说明。中断或失败时，待处理指令保存在会话里，可手动运行下一条。
- 扩展面板可管理 Skill、MCP 和子代理。工具目录可设置项目权限并通过常规审批调用工具。自动化面板可在创建计划前确认下次执行的本地日期和时间。列表显示下次执行和上次结果，Cron 在详情中查看。错过的时段不补跑。
- 直接调用本地工具、压缩会话或使用关闭工具调用的模型时，不会预先连接 MCP。普通对话可通过 `discover_mcp_tools` 按需加载目录；输入 `/mcp list` 可直接查询。Skill、子代理和工作流按各自声明的工具加载连接。
- MCP 连接并发发现，单个服务不可用不影响其他服务。成功的目录在当前进程内缓存 60 秒，配置变更会使缓存失效。缓存不包含授权。调用远程工具须在当前项目设置「允许并每次询问」，即便在完全访问模式下也要逐次确认。
- 当前会话有活跃后台命令、子代理或工作树任务时，对话顶部列出进度、耗时及可查看的日志，支持单项停止。默认开启失焦通知，审批和失败或中断即时提醒，成功任务耗时达到 30 秒才提醒。可在「通用与外观」关闭。
- 工具目录包括 `web_search`、`fetch_url`、`todo_write`、`diff_preview` 和 `run_tests`。可在「设置 → 上下文与记忆」的「联网搜索」配置并测试 SearXNG 地址，留空时读取 `LIANCODE_SEARXNG_URL`。SearXNG 需要启用 JSON 输出。搜索未配置或不可用时，会话提示原因并提供设置入口。已知网页地址可用 `fetch_url` 读取。需要审批时，测试工具会展示检测到的命令。项目测试可按规则记住批准，临时脚本不保存授权。Node 项目使用相同包管理器和相同测试声明时可以复用，Python 记忆按测试目录保存。
- 有审批入口的执行在任务开始时采集项目 Diff 基线，范围排除版本库元数据、常见依赖缓存和符号链接。文本 Diff 使用 UTF-8。大于 1 MiB 的文件按内容摘要比较并显示变更类型。
- 桌面会话的代码快照可从有文件变更的回复旁打开。Git 项目采集已跟踪文件和未被忽略的文件。预览会列出新增、修改和删除的文件。如果目标文件在该轮之后有变动，整个回滚会保留原状。快照以压缩文件保存在应用数据库旁的本地目录。

## 行为评测

用 `uv run --no-sync python -m liancode.evals` 运行离线行为回归，无需 API Key 或启动桌面。可按用例复跑、保存 JSON 并配对比较改动前后的结果，见[行为评测指南](docs/行为评测.md)。

## 项目结构

```text
LianCode/
├── desktop/
│   ├── scripts/             便携 Python 准备和桌面安装包构建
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
│   ├── tools/               工具注册、参数校验、权限、命令、Git、Diff 和办公文件读写
│   ├── extensions/         Skill 索引和加载、MCP 工具发现和调用
│   ├── memory/              项目规则、项目记忆和会话压缩
│   ├── orchestration/       会话待办、项目任务依赖、工作流和目标
│   ├── collaboration/       后台命令、Cron、团队、任务租约和 Git 工作树
│   ├── storage.py           SQLite 会话、执行事件、设置和检查点
│   └── ui/                  旧 PySide6 界面的面板和主题
├── tests/                   Python 核心、桥接、工具和 Harness 集成测试
├── .github/workflows/       Windows 和 macOS 安装包构建
├── docs/                    使用文档、设计规格和实施计划
├── .gitignore               Git 忽略规则
├── LianCode 项目开发书.md      产品范围、技术设计与验收基线
├── README.md                启动、使用与架构说明
├── pyproject.toml           Python 依赖和启动入口
└── uv.lock                  Python 依赖锁文件
```

## 功能模块调用关系

### 桌面和终端入口

- **桌面端**通过安装后的 Tauri 程序启动，源码模式可经 `liancode.desktop` 调用 `tauri_launcher.py` 启动。Rust 宿主运行 [Python 会话服务](liancode/agent/sidecar.py) 的桌面模式，安装版优先使用内置 Python。React 通过 `desktop_request` 把提交、审批、停止和项目文件浏览等操作交给 Rust，再由 Rust 经带令牌认证的本机 TCP 连接转发给 [桌面桥接](liancode/agent/desktop_bridge.py)。会话快照和增量事件经 Tauri Channel 推送。Rust 检测到 Sidecar 退出或心跳持续失败时会退避重启，界面重连后从最后收到的事件序号补齐。
- **终端端**由 [Ink 会话客户端](tui/src/session.ts) 直接连接单独启动的 Python 会话服务，通过相同的本机协议列出和继续已有会话。两种模式都由 [会话传输层](liancode/agent/transport.py) 管理运行、审批和事件回读，并通过 `sidecar.py` 调用同一个 Python Agent 核心。同一个数据库由一个会话服务持有写入锁。
- **桌面管理操作**在桥接层直接分派。项目和对话导航走 `desktop_workspace.py`，供应商走 `providers.py`，扩展和记忆管理走 `desktop_extensions.py`，工具目录和自动化面板走 `desktop_tools.py`。从工具目录发起的直接调用进入同一套工具执行和审批流程。到期计划由 `desktop_cron.py` 检查并提交执行。
- **运行观测**由 `desktop_doctor.py` 汇总环境检查，`collaboration/active.py` 汇总会话级后台活动。桌面通知使用独立事件订阅，由 [Rust 宿主](desktop/src-tauri/src/desktop_notifications.rs) 判断窗口焦点并处理系统提醒与唤醒。

### 一轮任务如何执行

1. `sidecar.py` 根据任务选择模型连接，从系统凭据库读取密钥，然后调用 [Agent.run](liancode/agent/runtime.py)。Agent 从 SQLite 读取历史，由 `memory/` 组装项目规则、相关记忆和会话上下文，并从 `extensions/` 加载适用的 Skill，按需发现 MCP 工具。
2. Agent Loop 通过 [模型适配层](liancode/agent/model.py) 请求模型。模型返回工具调用时，Agent 交给 [工具注册表](liancode/tools/registry.py) 校验参数、判定权限并执行。需要审批时，会话服务把请求交给当前客户端，结果经注册表回到 Agent 并进入下一次模型请求。
3. [Capabilities](liancode/agent/capabilities.py) 将 `orchestration/` 和 `collaboration/` 接入主循环。前者处理待办、任务依赖、工作流和目标，后者处理后台命令、计划、团队和工作树。工作流节点、配置的子代理和领取项目任务的团队成员都可复用 Agent Loop，各自使用对应的上下文和工具范围。
4. [Store](liancode/storage.py) 保存消息、运行状态、工具回执、用量事件和检查点。会话服务从这些记录向客户端提供快照和增量事件，服务重启时由 [恢复模块](liancode/agent/recovery.py) 核对未完成的执行。

## 文档与验证

- [项目开发书](LianCode%20项目开发书.md)记录产品范围、架构和验收口径。
- [实施计划](docs/实施计划.md)记录已交付模块、验证命令与手动验收。
- [任务与自动化](docs/任务与自动化.md)说明从项目任务编排到恢复执行的操作。
- [Ink 终端说明](tui/README.md)说明本地演示与连接已有会话的方法。

```powershell
uv run --no-sync python -m unittest discover -s tests -v
npm --prefix desktop test
npm --prefix tui test
cargo test --manifest-path desktop/src-tauri/Cargo.toml --locked
```

[跨模块测试](tests/test_harness_boundaries.py)覆盖会话压缩续接、记忆隔离、MCP 失败恢复与子代理权限。[办公工具测试](tests/test_office_tools.py)验证审批、拒绝覆盖、文件内容回读、图表工作簿和快照回滚。测试使用可控的模型响应和本机 MCP 服务。真实模型连接可从工作台使用自己的配置测试。
