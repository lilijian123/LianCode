import {randomUUID} from 'node:crypto';
import {createConnection} from 'node:net';
import type {Socket} from 'node:net';
import {createInterface} from 'node:readline';
import {setTimeout} from 'node:timers/promises';

export type Approval = {tool: string; target: string; effect: string; canReuse?: boolean};
export type SavedTask = {id: number; title: string; project: string};
export type Turn = {id: number; prompt: string; answer: string};
export type Phase = 'idle' | 'running' | 'approval';
export type State = {
	turns: Turn[];
	active: number | null;
	phase: Phase;
	approval: Approval | null;
	status: string;
};

export const initialState: State = {
	turns: [], active: null, phase: 'idle', approval: null, status: '就绪',
};

export type Action =
	| {type: 'start'; id: number; prompt: string}
	| {type: 'delta'; id: number; text: string}
	| {type: 'ask'; id: number; approval: Approval}
	| {type: 'answer'; id: number}
	| {type: 'finish'; id: number; status: string}
	| {type: 'notice'; status: string}
	| {type: 'rollback'};

export function reduceSession(state: State, action: Action): State {
	if (action.type === 'notice') return {...state, status: action.status};
	if (action.type === 'rollback') {
		if (state.active !== null) return state;
		return {...state, turns: state.turns.slice(0, -1), status: state.turns.length ? '已撤销最后一轮演示对话' : '暂无可撤销的对话'};
	}
	if (action.type === 'start') {
		if (state.active !== null) return state;
		return {...state, active: action.id, phase: 'running', status: '正在响应',
			turns: [...state.turns, {id: action.id, prompt: action.prompt, answer: ''}]};
	}
	if (action.id !== state.active) return state;
	switch (action.type) {
		case 'delta':
			return {...state, turns: state.turns.map(turn => turn.id === action.id
				? {...turn, answer: turn.answer + action.text} : turn)};
		case 'ask':
			return {...state, approval: action.approval, phase: 'approval', status: '等待权限确认'};
		case 'answer':
			return {...state, approval: null, phase: 'running', status: '正在响应'};
		case 'finish':
			return {...state, active: null, approval: null, phase: 'idle', status: action.status};
	}
}

export type RunOptions = {
	signal: AbortSignal;
	approve: (request: Approval) => Promise<boolean>;
};

export async function* demoStream(prompt: string, {signal, approve}: RunOptions): AsyncIterable<string> {
	let chunks = ['已收到请求。', '\n\n', '你输入了：\n', prompt, '\n\n', '这条响应由本地演示生成。'];
	if (prompt === '/tool' || prompt.startsWith('/tool ')) {
		const allowed = await approve({
			tool: 'write_file',
			target: prompt.slice(5).trim() || 'demo.txt',
			effect: '模拟写入一个项目文件',
		});
		chunks = allowed ? ['已批准。', '\n', '模拟写入完成。'] : ['已拒绝。', '\n', '本次工具调用已结束。'];
	}
	for (const chunk of chunks) {
		await setTimeout(130, undefined, {signal});
		yield chunk;
	}
}

type SessionEvent = {seq: number; kind: string; data: unknown};
type RemoteApproval = {approval_id: string; description: string; can_reuse?: boolean};
type Snapshot = {
	active: boolean;
	approval: RemoteApproval | null;
	messages: {role: string; content?: string}[];
};
export type RemoteState = State & {approvalId?: string; activity?: string[]};

class SessionRequestError extends Error {}

export class LocalSessionClient {
	private socket?: Socket;
	private lines?: AsyncIterator<string>;
	private tail: Promise<unknown> = Promise.resolve();
	private closed = false;

	constructor(readonly port: number, private readonly token: string, readonly task: number) {}

	private async exchange<T>(request: object): Promise<T> {
		this.socket!.write(JSON.stringify(request) + '\n');
		const line = await this.lines!.next();
		if (line.done) throw new Error('本机会话连接已断开');
		const result = JSON.parse(line.value);
		if (!result.ok) throw new SessionRequestError(result.error);
		return result as T;
	}

	private async send<T>(request: object): Promise<T> {
		if (this.closed) throw new Error('本机会话连接已关闭');
		try {
			if (!this.socket || this.socket.destroyed) {
				const socket = createConnection({host: '127.0.0.1', port: this.port});
				this.socket = socket;
				socket.on('error', () => {});
				socket.setTimeout(5000, () => socket.destroy());
				const reader = createInterface({input: socket, crlfDelay: Infinity});
				reader.on('error', () => {});
				this.lines = reader[Symbol.asyncIterator]();
				await this.exchange({op: 'auth', token: this.token});
			}
			return await this.exchange<T>(request);
		} catch (error) {
			if (!(error instanceof SessionRequestError) || error.message === 'unauthorized') this.socket?.destroy();
			throw error;
		}
	}

	private request<T>(operation: object, scoped = true): Promise<T> {
		const result = this.tail.then(() => this.send<T>(scoped ? {...operation, task: this.task} : operation));
		this.tail = result.catch(() => {});
		return result;
	}

	async submit(prompt: string) {
		const operation = {op: 'submit', prompt, request_id: randomUUID()};
		try {
			await this.request(operation);
		} catch (error) {
			if (error instanceof SessionRequestError) throw error;
			await this.request(operation);
		}
	}

	async approve(approvalId: string, allow: boolean, reuse = false) {
		await this.request({op: 'approve', approval_id: approvalId, allow, ...(allow && reuse ? {reuse: true} : {})});
	}

	async listTasks() {
		const {tasks} = await this.request<{tasks: SavedTask[]}>({op: 'list_tasks'}, false);
		return tasks;
	}

	forTask(task: number) {
		return new LocalSessionClient(this.port, this.token, task);
	}

	async stop() {
		await this.request({op: 'stop'});
	}

	close() {
		this.closed = true;
		this.socket?.destroy();
	}

	async watch(signal: AbortSignal, update: (state: RemoteState) => void) {
		let cursor = 0;
		let refresh = true;
		let live = '';
		let detail = '';
		let status = '就绪';
		let activity: string[] = [];
		let following = false;
		let state: RemoteState = initialState;
		while (!signal.aborted) {
			try {
				const {events} = await this.request<{events: SessionEvent[]}>({op: 'events', after: cursor});
				if (refresh || events.length) {
					const snapshot = await this.request<Snapshot>({op: 'snapshot'});
					for (const {seq, kind, data} of events) {
						cursor = seq;
						if (kind === 'transport_submitted') {
							following = true;
							live = detail = '';
							activity = [];
							status = '正在响应';
						} else if (following && kind === 'text') {
							live += data as string;
						} else if (following && kind === 'state') {
							detail = (data as {detail: string}).detail;
						} else if (following && kind === 'transport_error') {
							detail = data as string;
						} else if (kind === 'tool_started') {
							const {name} = data as {name: string};
							activity.push(`工具 · ${name} · 开始`);
						} else if (kind === 'tool_finished') {
							const {name, status, duration_ms} = data as {name: string; status: string; duration_ms: number};
							const result = {completed: '完成', failed: '失败', denied: '拒绝', cancelled: '取消'}[status] ?? status;
							activity.push(`工具 · ${name} · ${result} · ${duration_ms} ms`);
						} else if (kind === 'transport_finished') {
							status = (data as {status: string}).status;
							following = false;
						} else if (!following && kind === 'run_started') {
							live = detail = '';
							activity = [];
							status = '就绪';
						}
					}
					const turns: Turn[] = [];
					for (const message of snapshot.messages) {
						if (message.role === 'user' && typeof message.content === 'string') {
							turns.push({id: turns.length, prompt: message.content, answer: ''});
						} else if (message.role === 'assistant' && typeof message.content === 'string' && turns.length) {
							turns[turns.length - 1].answer += message.content;
						}
					}
					const last = turns.at(-1);
					if (last && live && (snapshot.active || live.startsWith(last.answer))) last.answer = live;
					const [tool = '', target = '', ...effect] = snapshot.approval?.description.split('\n') ?? [];
					state = {
						turns, active: snapshot.active ? 0 : null,
						phase: snapshot.approval ? 'approval' : snapshot.active ? 'running' : 'idle',
						approval: snapshot.approval ? {
							tool, target, effect: effect.join('\n'), canReuse: snapshot.approval.can_reuse === true,
						} : null,
						approvalId: snapshot.approval?.approval_id,
						activity: [...activity],
						status: snapshot.approval ? '等待权限确认' : snapshot.active ? '正在响应'
							: detail ? status + ' · ' + detail : status,
					};
					if (!signal.aborted) update(state);
					refresh = false;
				}
			} catch (error) {
				if (signal.aborted) return;
				if (error instanceof SessionRequestError) {
					update({...state, status: '连接失败 · ' + error.message});
					return;
				}
				update({...state, status: '连接断开，正在重连'});
				refresh = true;
			}
			await setTimeout(200, undefined, {signal}).catch(() => {});
		}
	}
}
