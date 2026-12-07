# LianCode Ink 终端

## 技术选型与架构映射

终端界面使用 Node.js 22+、TypeScript、React 19 和 Ink 7。Ink 的 `Box` 和 `Text` 负责终端布局。终端连接独立启动的 Python 会话服务，可继续 Tauri 桌面端已保存的任务。

| 当前桌面端 | 终端前端 | 行为 |
| --- | --- | --- |
| 主窗口、分栏与标签 | `App` 和纵向 `Box` | 历史消息、当前操作和状态栏依次排列。需要详情时由命令切换视图 |
| 项目树与对话列表 | 斜杠命令与选择面板 | `/sessions` 列出已保存会话及所属项目，键盘选择后加载对话 |
| 对话正文 | 消息视图与活动响应 | 用户消息靠右，LianCode 回复和执行信息靠左，支持流式追加和翻页 |
| 多行输入框 | `Composer` 与 `useInput`、`usePaste` | 单入口处理自然语言和斜杠命令，区分按键与多行粘贴 |
| 权限对话框 | 内联审批 `ApprovalPanel` | 显示工具、目标和预计影响，审批获得按键优先权 |
| 运行状态 | `StatusBar` | 显示当前模式、运行与审批状态 |
| 停止按钮 | Esc 或 Ctrl+C | 取消活动运行并保留已接收输出 |

流式接口采用 TypeScript `AsyncIterable`，取消采用 `AbortController`。示例在一个 `useInput` 中按当前模式分发按键。增加项目面板后，用 `useFocus` 和 `useFocusManager` 管理可切换区域，模态区域仍应独占快捷键入口。参考 [Ink 官方说明](https://github.com/vadimdemedes/ink)。

### 交互与状态

演示会话由 React `useReducer` 管理。连接本机服务时，`LocalSessionClient` 消费会话快照和增量事件，输入草稿与审批选项由界面管理。

Enter 发送，Ctrl+O 换行，支持上报组合键的终端也可用 Shift+Enter。方向键可移动输入光标，多行粘贴从光标处插入。PageUp 和 PageDown 翻阅对话。审批中 Tab 切换，Enter 确认，默认选中拒绝。可复用的本地文件操作会提供本轮同文件同类操作授权，换文件、工具或执行者时重新判断。Esc 中断，运行期间 Ctrl+C 也会中断，空闲时 Ctrl+C 退出。`/help` 查看命令，`/tool demo.txt` 触发模拟审批，`/rollback` 撤销最后一轮演示对话。

连接本机服务时，可用 `/sessions` 或 Ctrl+T 进入会话列表，使用方向键和 Enter 选择。切换会话会断开旧界面的事件订阅，原任务仍在本机服务中运行。Ctrl+D 退出界面后也可以重新连接。

运行时仍可输入。Enter 将文字加入下一轮，`/steer <指令>` 在下一个工具边界调整方向。审批时用 Ctrl+E 切换到补充指令输入，`/queue-next` 可继续处理暂停的队列。

按界面显示的轮次编号使用 `/thinking [轮次]`、`/edit <轮次> <新消息>`、`/regenerate <轮次>` 或 `/fork <轮次>`。`/open <相对路径>` 预览工作区文件，`/copy <轮次> [代码块编号]` 向支持 OSC 52 的终端发送复制请求。

## 运行终端界面

在项目的 `tui` 目录执行以下命令。

~~~powershell
npm ci
npm run build
npm start
~~~

不带参数会启动本地演示。要连接桌面端已有的任务，先关闭桌面端，再到项目根目录列出任务 ID。Windows 上的默认数据库路径如下。

~~~powershell
$store = Join-Path $env:LOCALAPPDATA 'LianCode\liancode.db'
uv run --no-sync python -m liancode.agent.sidecar --store $store --list-tasks |
    ConvertFrom-Json | Format-Table id,title,project
~~~

在两个终端中把 `LIANCODE_SESSION_TOKEN` 设置为同一个随机值。在第一个终端从项目根目录启动服务。

~~~powershell
$env:LIANCODE_SESSION_TOKEN = '<本次会话的随机令牌>'
uv run --no-sync python -m liancode.agent.sidecar --store $store --port 8765
~~~

默认使用任务上次保存的模型连接。还未运行过的任务需要通过 `--model <桌面端保存的连接名称>` 指定连接。服务只监听 `127.0.0.1`，模型密钥继续从系统凭据库读取。

在第二个终端从 `tui` 目录启动 Ink，将任务 ID 换成列表里的实际值。

~~~powershell
$env:LIANCODE_SESSION_TOKEN = '<同一个随机令牌>'
npm start -- --port 8765 --task 42
~~~

Enter 提交输入，审批界面支持 Y 与 N。Esc 停止当前运行。Ctrl+D 关闭当前 Ink 界面，服务会继续运行任务。在同一端口和任务 ID 再次启动 Ink，可恢复历史、未完成的输出和待审批请求。桌面端和本机会话服务共享数据库时，由一个进程持有写入锁。

| 文件 | 职责 |
| --- | --- |
| [src/cli.tsx](src/cli.tsx) | 检查交互式终端并启动 Ink |
| [src/app.tsx](src/app.tsx) | 主 App、流式消息、输入区、状态栏、权限确认和键盘分发 |
| [src/session.ts](src/session.ts) | reducer、本地模拟流和回环会话客户端 |
| [../liancode/agent/sidecar.py](../liancode/agent/sidecar.py) | 启动 Python 会话服务，接入 SQLite、模型连接和 Agent |
| [test/session.test.mjs](test/session.test.mjs) | 使用真实 Ink 渲染器注入按键并验证终端结果 |

`npm test` 会重新编译并测试演示交互、本机会话请求与断线补读。

## 功能范围

终端连接模式从已有会话开始，通过 `/sessions` 选择任务。当前模型管理、工作区 Diff 与快照回滚、上下文构成仪表、`/doctor` 体检和后台任务面板由 [桌面工作台](../README.md#工作台) 提供。终端的 `/rollback` 仅用于演示对话。

## 避坑清单

- **长列表与流式 Markdown。** 按实际换行后的终端行数限制可见范围。大量会话采用分页和滚动锚点。已完成的输出可视场景使用 Ink `Static` 写入 scrollback，当前响应批量追加。避免每个 token 重解析整段 Markdown，代码围栏和段落稳定后再渲染。
- **动画与高频渲染。** 终端以行重绘。优先使用轻量状态指示，合并频繁 delta，避免动画与流式响应同时刷新整屏。
- **中文、Emoji 和 IME。** 用 Unicode 字素分割处理删除，用显示列宽处理对齐与换行。骨架用 `Intl.Segmenter` 和 `wrap-ansi`，生产级光标编辑要把逻辑索引映射到终端列并配置 IME 光标位置。实测中英文混排、组合附加符号和 Emoji。
- **终端兼容。** 验证 Windows Terminal、macOS 终端、SSH 和 tmux 的键码、大小变化和粘贴行为。Shift+Enter 取决于终端是否上报修饰键，Ctrl+O 可换行。输出端过滤模型和工具文本中的终端控制序列。管道和 CI 环境应由后端批处理入口提供文本或 JSON 输出。
