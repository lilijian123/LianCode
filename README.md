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

## 项目结构

```text
liancode/
  desktop.py      桌面启动兼容入口
  ui/             旧控件的兼容代码与回归覆盖
  agent/          模型协议、Agent Loop、Hooks 和能力接线
  memory/         项目知识、会话压缩、记忆提取与合并
  tools/          工具注册、权限、Shell 与 Diff
  extensions/     Skill 和 MCP
  orchestration/  待办、任务依赖、工作流和目标
  collaboration/  后台任务、Cron、团队和工作树
  storage.py      会话、事件和本地配置
desktop/         React 工作台和 Tauri 原生宿主
tests/           核心、工具、桌面桥接和 MCP 集成验证
docs/            实施计划
```

日常使用见 [任务与自动化](docs/任务与自动化.md)，产品范围见 [LianCode 项目开发书](LianCode%20项目开发书.md)。

```powershell
uv run --no-sync python -m unittest discover -s tests -v
```

测试使用可控的模型响应和本机 MCP 服务。真实模型连接可从工作台使用自己的配置测试。
