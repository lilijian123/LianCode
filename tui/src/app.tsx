import {useEffect, useMemo, useReducer, useRef, useState} from 'react';
import {Box, Text, useApp, useInput, usePaste, useStdout} from 'ink';
import stripAnsi from 'strip-ansi';
import wrapAnsi from 'wrap-ansi';
import {demoStream, initialState, reduceSession} from './session.js';
import type {Approval, LocalSessionClient, RemoteState, RunOptions, SavedTask, Turn} from './session.js';

const commands = [
	['/help', '查看命令和快捷键'],
	['/tool [路径]', '演示一次工具审批'],
	['/rollback', '撤销最后一轮演示对话'],
	['/exit', '退出'],
] as const;
const remoteCommands = [commands[0], ['/sessions', '切换已保存会话 · Ctrl+T'],
	['/fork <轮次>', '从助手回复创建分支'], ['/regenerate <轮次>', '在新分支重新生成'],
	['/edit <轮次> <消息>', '编辑并在新分支发送'], ['/thinking [轮次]', '展开或收起思考过程'],
	['/steer <指令>', '在工具调用间隙改变方向'], ['/queue-next', '运行下一条待处理指令'],
	['/open <路径>', '预览工作区文件'], ['/copy <轮次> [代码块]', '通过终端复制代码'],
	commands[3]] as const;
const approvalChoices = ['拒绝 [n]', '本次批准 [y]', '本轮同文件同类批准'] as const;
const graphemes = new Intl.Segmenter(undefined, {granularity: 'grapheme'});
type ActiveRun = {id: number; controller: AbortController; reply?: (accepted: boolean) => void};
const emptyDraft = {text: '', cursor: 0};
const noActivity: string[] = [];

function clean(text: string) {
	return stripAnsi(text).replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/g, '');
}

export function MessageStream({turns, columns, height, activity = noActivity, expandedThinking}: {
	turns: Turn[]; columns: number; height: number; activity?: string[]; expandedThinking?: number;
}) {
	const [scrollEnd, setScrollEnd] = useState<number | null>(null);
	const lines = useMemo(() => {
		const rows: {text: string; color?: string; right?: boolean; dim?: boolean}[] = [];
		const userColumns = Math.max(1, Math.floor(columns * 0.75));
		for (const turn of turns) {
			rows.push({text: turn.userId === undefined ? '你' : `你 · 第 ${turn.id + 1} 轮`, color: 'cyan', right: true});
			rows.push(...wrapAnsi(turn.prompt, userColumns, {hard: true, trim: false}).split('\n')
				.map(text => ({text, right: true})));
			rows.push({text: 'LianCode', color: 'magenta'});
			for (const instruction of turn.steering ?? []) {
				rows.push(...wrapAnsi('转向 · ' + instruction, columns, {hard: true}).split('\n').map(text => ({text, dim: true})));
			}
			if (turn.thinking) {
				const summary = turn.thinkingLive ? '思考中' : '思考过程';
				rows.push({text: `${summary} · ${((turn.thinkingMs ?? 0) / 1000).toFixed(1)} 秒`, dim: true});
				if (expandedThinking === turn.id) rows.push(...wrapAnsi(turn.thinking, columns, {hard: true})
					.split('\n').map(text => ({text, dim: true})));
			}
			if (turn === turns.at(-1)) for (const detail of activity) {
				rows.push(...wrapAnsi(detail, columns, {hard: true}).split('\n').map(text => ({text, dim: true})));
			}
			if (turn.answer) rows.push(...wrapAnsi(turn.answer, columns, {hard: true, trim: false})
				.split('\n').map(text => ({text})));
			rows.push({text: ''});
		}
		return rows;
	}, [turns, columns, activity, expandedThinking]);
	const end = Math.min(lines.length, Math.max(scrollEnd ?? lines.length, height));
	useInput((_input, key) => {
		if (key.pageUp && lines.length > height) setScrollEnd(Math.max(height, end - height));
		if (key.pageDown) setScrollEnd(end + height < lines.length ? end + height : null);
	});
	return <Box width={columns} flexDirection="column" minHeight={1}>
		{lines.slice(Math.max(0, end - height), end).map((line, index) => <Box key={index} justifyContent={line.right ? 'flex-end' : 'flex-start'}>
			<Text color={line.color} dimColor={line.dim} wrap="truncate-end">{line.text || ' '}</Text>
		</Box>)}
	</Box>;
}

export function Composer({draft, cursor, columns}: {draft: string; cursor: number; columns: number}) {
	const caret = '\x1b[7m▏\x1b[27m';
	const rows = wrapAnsi(draft.slice(0, cursor) + caret + draft.slice(cursor), columns,
		{hard: true, wordWrap: false, trim: false}).split('\n');
	const first = Math.min(Math.max(0, rows.length - 4), Math.max(0, rows.findIndex(row => row.includes(caret))));
	return <Box flexDirection="column" borderStyle="round" borderColor="cyan" paddingX={1}>
		{rows.slice(first, first + 4).map((row, index) => <Text key={index}>{row || ' '}</Text>)}
		{!draft && <Text dimColor>输入编程需求或 /help</Text>}
	</Box>;
}

export function StatusBar({status, busy, columns, remote}: {status: string; busy: boolean; columns: number; remote: boolean}) {
	return <Box flexDirection={columns < 60 ? 'column' : 'row'} justifyContent="space-between" columnGap={1}>
		<Box flexShrink={1}><Text color={busy ? 'yellow' : 'green'} wrap="hard">Harness · {status}</Text></Box>
		<Text dimColor wrap="truncate-end">{busy && remote ? 'Enter 排队 · /steer 转向 · Esc 中断'
			: 'Enter 发送 · Ctrl+O 换行 · PgUp/PgDn 翻阅'}</Text>
	</Box>;
}

export function ApprovalPanel({request, selected}: {request: Approval; selected: number}) {
	return <Box flexDirection="column" borderStyle="round" borderColor="yellow" paddingX={1}>
		<Text bold color="yellow">Harness · 工具权限确认</Text>
		<Text wrap="truncate-end">{request.tool} · {request.target}</Text>
		<Text>{request.effect}</Text>
		{approvalChoices.slice(0, request.canReuse ? 3 : 2).map((label, index) => (
			<Text key={label} bold={index === selected} color={index === selected ? 'yellow' : undefined}
				wrap="truncate-end">{index === selected ? '› ' : '  '}{label}</Text>
		))}
		<Text dimColor>Tab 切换 · Enter 确认 · Esc 中断</Text>
	</Box>;
}

type AppProps = {
	stream?: (prompt: string, options: RunOptions) => AsyncIterable<string>;
	remote?: LocalSessionClient;
};

export function App({stream = demoStream, remote: initialRemote}: AppProps) {
	const [remote, setRemote] = useState(initialRemote);
	return <SessionView key={remote?.task} stream={stream} remote={remote} onTask={setRemote}/>;
}

function SessionView({stream, remote, onTask}: AppProps & {
	stream: NonNullable<AppProps['stream']>;
	onTask: (remote: LocalSessionClient) => void;
}) {
	const [demo, dispatch] = useReducer(reduceSession, initialState);
	const [remoteState, setRemoteState] = useState<RemoteState>({...initialState, status: '正在连接'});
	const state = remote ? remoteState : demo;
	const [draft, setDraft] = useState(emptyDraft);
	const [selection, setSelection] = useState<{approval: string | Approval; index: number}>();
	const [help, setHelp] = useState(false);
	const [tasks, setTasks] = useState<SavedTask[] | null | undefined>(null);
	const [taskIndex, setTaskIndex] = useState(0);
	const [expandedThinking, setExpandedThinking] = useState<number>();
	const [approvalInput, setApprovalInput] = useState<string>();
	const [file, setFile] = useState<{path: string; content: string; truncated: boolean}>();
	const [fileStart, setFileStart] = useState(0);
	const [historyVersion, resetHistory] = useReducer((value: number) => value + 1, 0);
	const {exit} = useApp();
	const {stdout} = useStdout();
	const [size, setSize] = useState(() => ({width: stdout.columns || 80, rows: stdout.rows || 24}));
	const counter = useRef(0);
	const current = useRef<ActiveRun | null>(null);
	const submitting = useRef(false);
	const approvalId = remoteState.approvalId;
	const approval = approvalId ?? state.approval;
	const choice = selection && selection.approval === approval ? selection.index : 0;
	const canReuse = Boolean(remote && state.approval?.canReuse);
	const editingDuringApproval = Boolean(approvalId && approvalInput === approvalId);
	const history = useMemo(() => remote ? state.turns.map(turn => ({
		...turn, prompt: clean(turn.prompt), answer: clean(turn.answer),
		thinking: turn.thinking ? clean(turn.thinking) : undefined, steering: turn.steering?.map(clean),
	})) : state.turns, [remote, state.turns]);
	const activity = useMemo(() => remoteState.activity?.map(clean), [remoteState.activity]);

	useEffect(() => {
		const resize = () => setSize({width: stdout.columns || 80, rows: stdout.rows || 24});
		stdout.on('resize', resize);
		return () => {stdout.off('resize', resize);};
	}, [stdout]);
	useEffect(() => () => {
		current.current?.controller.abort();
		current.current?.reply?.(false);
	}, []);
	useEffect(() => {
		if (!remote) return;
		const controller = new AbortController();
		void remote.watch(controller.signal, setRemoteState);
		return () => {
			controller.abort();
			remote.close();
		};
	}, [remote]);
	async function send<T>(operation: () => Promise<T>) {
		try {
			return await operation();
		} catch (error) {
			const message = clean(error instanceof Error ? error.message : String(error));
			setRemoteState(value => ({...value, status: '请求失败 · ' + message}));
		}
	}

	function stop() {
		if (remote) {
			if (state.active !== null) void send(() => remote.stop());
			return;
		}
		const run = current.current;
		if (!run) return;
		current.current = null;
		run.controller.abort();
		run.reply?.(false);
		dispatch({type: 'finish', id: run.id, status: '已中断，保留已接收的内容'});
	}

	async function openSessions() {
		if (!remote || tasks !== null) return;
		setTasks(undefined);
		setHelp(false);
		const saved = await send(() => remote.listTasks());
		setTaskIndex(Math.max(0, saved?.findIndex(task => task.id === remote.task) ?? 0));
		setTasks(value => value === undefined ? saved ?? null : value);
	}

	function insert(text: string) {
		setDraft(value => ({
			text: value.text.slice(0, value.cursor) + text + value.text.slice(value.cursor),
			cursor: value.cursor + text.length,
		}));
	}

	async function submit() {
		const prompt = draft.text.trim();
		if (!prompt || current.current || submitting.current) return;
		setDraft(emptyDraft);
		setHelp(prompt === '/help');
		if (prompt === '/help') return;
		if (prompt === '/exit') {exit(); return;}
		if (remote && prompt === '/sessions') {void openSessions(); return;}
		resetHistory();
		if (remote) {
			submitting.current = true;
			try {
				const navigation = /^\/(fork|regenerate|edit)\s+(\d+)(?:\s+([\s\S]+))?$/.exec(prompt);
				if (navigation) {
					const mode = navigation[1] as 'fork' | 'regenerate' | 'edit';
					const turn = state.turns[Number(navigation[2]) - 1];
					const anchor = mode === 'fork' ? turn?.replyId : turn?.userId;
					if (anchor === undefined || mode === 'edit' && !navigation[3]?.trim()) {
						setRemoteState(previous => ({...previous, status: '请选择有效轮次并填写新消息'}));
						return;
					}
					const branch = await send(() => remote.branch(anchor, mode, navigation[3]));
					if (branch) {
						const next = remote.forTask(branch.task.id);
						if (branch.prompt) await send(() => next.submit(branch.prompt!));
						onTask(next);
					}
				} else if (prompt === '/thinking' || prompt.startsWith('/thinking ')) {
					const requested = prompt === '/thinking' ? state.turns.at(-1)?.id : Number(prompt.slice(10)) - 1;
					setExpandedThinking(previous => previous === requested ? undefined : requested);
				} else if (prompt.startsWith('/open ')) {
					setFileStart(0);
					setFile(await send(() => remote.openFile(prompt.slice(6).trim())));
				} else if (prompt.startsWith('/copy ')) {
					const [round, block = '1'] = prompt.slice(6).trim().split(/\s+/);
					const answer = state.turns[Number(round) - 1]?.answer ?? '';
					const blocks = [...answer.matchAll(/^ {0,3}(`{3,}|~{3,})[^\n]*\n([\s\S]*?)\n {0,3}\1[ \t]*$/gm)];
					const code = blocks[Number(block) - 1]?.[2];
					if (code !== undefined) stdout.write('\x1b]52;c;' + Buffer.from(code).toString('base64') + '\x07');
					setRemoteState(previous => ({...previous, status: code === undefined ? '找不到对应代码块' : '已向终端发送复制请求'}));
				} else if (prompt === '/queue-next') {
					await send(() => remote.queueNext());
				} else if (prompt.startsWith('/steer ')) {
					await send(() => remote.instruct(prompt.slice(7).trim(), 'steer'));
				} else if (state.active !== null) {
					await send(() => remote.instruct(prompt, 'queue'));
				} else {
					await send(() => remote.submit(prompt));
				}
			} finally {
				submitting.current = false;
			}
			return;
		}
		if (prompt === '/rollback') {dispatch({type: 'rollback'}); return;}
		if (prompt.startsWith('/') && prompt !== '/tool' && !prompt.startsWith('/tool ')) {
			dispatch({type: 'notice', status: '未知命令，使用 /help 查看列表'});
			return;
		}
		const run: ActiveRun = {id: ++counter.current, controller: new AbortController()};
		current.current = run;
		dispatch({type: 'start', id: run.id, prompt});
		let status = '响应完成';
		try {
			for await (const text of stream(prompt, {
				signal: run.controller.signal,
				approve: request => new Promise(resolve => {
					if (run.controller.signal.aborted) {resolve(false); return;}
					run.reply = resolve;
					setSelection(undefined);
					dispatch({type: 'ask', id: run.id, approval: request});
				}),
			})) {
				if (current.current !== run) return;
				dispatch({type: 'delta', id: run.id, text: clean(text)});
			}
		} catch (error) {
			status = '请求失败 · ' + clean(error instanceof Error ? error.message : String(error));
		} finally {
			if (current.current === run) {
				current.current = null;
				dispatch({type: 'finish', id: run.id, status});
			}
		}
	}

	useInput((input, key) => {
		if (remote && key.ctrl && input === 'd') {exit(); return;}
		if (key.ctrl && input === 'c') {
			if (current.current || state.active !== null) stop(); else exit();
			return;
		}
		const run = current.current;
		if (key.escape) {
			if (file) setFile(undefined);
			else if (editingDuringApproval) setApprovalInput(undefined);
			else if (!approval && tasks !== null) setTasks(null);
			else stop();
			setHelp(false);
			return;
		}
		if (approvalId && key.ctrl && input === 'e') {
			setApprovalInput(editingDuringApproval ? undefined : approvalId);
			return;
		}
		if (approval && !editingDuringApproval) {
			const count = canReuse ? 3 : 2;
			if (key.tab || key.leftArrow || key.rightArrow || key.upArrow || key.downArrow) {
				const direction = key.leftArrow || key.upArrow || (key.tab && key.shift) ? -1 : 1;
				setSelection({approval, index: (choice + direction + count) % count});
			}
			const shortcut = key.ctrl || key.meta ? '' : input.toLowerCase();
			if (key.return || shortcut === 'y' || shortcut === 'n') {
				const decision = key.return ? choice : Number(shortcut === 'y');
				if (remote && approvalId) void send(() => remote.approve(approvalId, decision !== 0, decision === 2));
				else if (run?.reply) {
					const reply = run.reply;
					run.reply = undefined;
					dispatch({type: 'answer', id: run.id});
					reply(decision !== 0);
				}
			}
			return;
		}
		if (remote && key.ctrl && input === 't') {void openSessions(); return;}
		if (file) {
			if (key.pageUp) setFileStart(position => Math.max(0, position - historyRows));
			if (key.pageDown) setFileStart(position => Math.min(Math.max(0, file.content.split('\n').length - historyRows),
				position + historyRows));
			return;
		}
		if (remote && tasks !== null) {
			if (tasks?.length) {
				if (key.upArrow) setTaskIndex(index => Math.max(0, index - 1));
				if (key.downArrow) setTaskIndex(index => Math.min(tasks.length - 1, index + 1));
				if (key.return) {
					const task = tasks[taskIndex];
					if (task.id !== remote.task) onTask(remote.forTask(task.id));
					else setTasks(null);
				}
			}
			return;
		}
		if (!remote && (run || state.active !== null)) return;
		if ((key.ctrl && input === 'o') || (key.return && key.shift)) insert('\n');
		else if (key.return) void submit();
		else if (key.leftArrow || key.rightArrow || key.backspace || key.delete || key.home || key.end) {
			setDraft(value => {
				const {text, cursor} = value;
				const segments = graphemes.segment(text);
				const previous = segments.containing(cursor - 1)?.index ?? 0;
				const next = cursor + (segments.containing(cursor)?.segment.length ?? 0);
				if (key.backspace) return {text: text.slice(0, previous) + text.slice(cursor), cursor: previous};
				if (key.delete) return {text: text.slice(0, cursor) + text.slice(next), cursor};
				if (key.home) return {text, cursor: text.slice(0, cursor).lastIndexOf('\n') + 1};
				if (key.end) {
					const end = text.indexOf('\n', cursor);
					return {text, cursor: end === -1 ? text.length : end};
				}
				return {text, cursor: key.leftArrow ? previous : next};
			});
		} else if (input && !key.ctrl && !key.meta && !key.tab && !key.upArrow && !key.downArrow) insert(clean(input));
	});
	usePaste(text => {
		if (!file && (!approval || editingDuringApproval) && !current.current
			&& (remote || state.active === null) && tasks === null) insert(clean(text));
	});

	const available = remote ? remoteCommands : commands;
	const matching = help ? available : /^\/\S*$/.test(draft.text)
		? available.filter(([name]) => name.startsWith(draft.text)) : [];
	const columns = Math.max(1, size.width - 6);
	const statusRows = size.width < 62 ? 2 : 1;
	const approvalRows = state.approval ? 4 + Number(canReuse) : 0;
	const historyRows = Math.max(1, size.rows - 10 - statusRows - matching.length - approvalRows);
	const taskRows = Math.max(1, size.rows - 6 - statusRows);
	const pickerStart = Math.max(0, Math.min(taskIndex, (tasks?.length ?? 0) - taskRows));
	return <Box flexDirection="column" paddingX={1}>
		<Text bold color="magenta">LianCode <Text dimColor>· {remote ? `任务 ${remote.task}` : '终端演示'}</Text></Text>
		{tasks !== null && !state.approval ? (
			<Box flexDirection="column" borderStyle="round" borderColor="cyan" paddingX={1}>
				<Text bold>已保存会话</Text>
				{tasks === undefined ? <Text>正在加载会话</Text>
					: tasks.length === 0 ? <Text>暂无已保存会话</Text> : tasks.slice(pickerStart, pickerStart + taskRows)
						.map((task, index) => {
							const selected = pickerStart + index === taskIndex;
							return <Text key={task.id} bold={selected} color={selected ? 'cyan' : undefined} wrap="truncate-end">
								{selected ? '› ' : '  '}{task.id} · {clean(task.title)} · {clean(task.project)}
								{task.id === remote?.task ? '（当前）' : ''}
							</Text>;
						})}
				<Text dimColor wrap="truncate-end">↑/↓ 选择 · Enter 切换 · Esc 返回</Text>
			</Box>
		) : file ? <Box flexDirection="column" borderStyle="round" paddingX={1}>
			<Text bold>{clean(file.path)} · PgUp/PgDn 翻页 · Esc 返回</Text>
			<Text>{clean(file.content).split('\n').slice(fileStart, fileStart + historyRows).join('\n')}</Text>
			{file.truncated && <Text dimColor>仅显示文件开头 60,000 个字符</Text>}
		</Box> : <>
			<MessageStream key={historyVersion} turns={history} columns={Math.max(1, size.width - 2)}
				height={historyRows} activity={activity} expandedThinking={expandedThinking}/>
			{matching.map(([name, detail]) => <Text key={name} dimColor>{name} · {detail}</Text>)}
			{remoteState.inputs?.length ? <Text dimColor wrap="truncate-end">
				{remoteState.inputs.map(item => `${item.kind === 'steer' ? '待转向' : '下一轮'} · ${clean(item.prompt)}`).join(' ｜ ')}
			</Text> : null}
			{state.approval && <ApprovalPanel request={{tool: clean(state.approval.tool), target: clean(state.approval.target),
				effect: clean(state.approval.effect), canReuse}} selected={choice}/>}
			{approvalId && <Text dimColor>Ctrl+E {editingDuringApproval ? '返回审批按键' : '输入补充说明'}</Text>}
			{(state.phase === 'idle' || (remote && (!approval || editingDuringApproval))) &&
				<Composer draft={draft.text} cursor={draft.cursor} columns={columns}/>}
		</>}
		<StatusBar status={clean(state.status)} busy={state.phase !== 'idle'}
			columns={Math.max(1, size.width - 2)} remote={Boolean(remote)}/>
	</Box>;
}
