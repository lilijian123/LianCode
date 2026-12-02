import assert from 'node:assert/strict';
import {createServer} from 'node:net';
import {createInterface} from 'node:readline';
import {PassThrough} from 'node:stream';
import {setTimeout} from 'node:timers/promises';
import test from 'node:test';
import {createElement} from 'react';
import {render, renderToString} from 'ink';
import {App, MessageStream} from '../dist/app.js';
import * as session from '../dist/session.js';
const {initialState, reduceSession} = session;

test('窄终端中的中文长消息换行后仍能区分左右角色', () => {
	const frame = renderToString(createElement(MessageStream, {
		turns: [{id: 1, prompt: '请检查这段没有空格的中文长句', answer: '正在读取文件\n读取完成'}], columns: 18, height: 12,
	}), {columns: 18});
	const lines = frame.split('\n');
	const user = lines.findIndex(line => line.trim() === '你');
	const harness = lines.findIndex(line => line.startsWith('LianCode'));
	assert.ok(user >= 0 && harness > user + 2, frame);
	for (const line of lines.slice(user, harness)) assert.match(line, /^ +\S/, frame);
	assert.equal(lines.slice(user + 1, harness).map(line => line.trim()).join(''), '请检查这段没有空格的中文长句');
	assert.deepEqual(lines.slice(harness + 1, harness + 3), ['正在读取文件', '读取完成']);
});

test('中断保留已显示内容，旧 delta 不会污染新一轮', () => {
	let state = reduceSession(initialState, {type: 'start', id: 1, prompt: '第一轮'});
	state = reduceSession(state, {type: 'delta', id: 1, text: '先返回一段'});
	state = reduceSession(state, {type: 'finish', id: 1, status: '已中断'});
	state = reduceSession(state, {type: 'start', id: 2, prompt: '第二轮'});
	state = reduceSession(state, {type: 'delta', id: 1, text: '旧消息'});
	assert.equal(state.turns[0].answer, '先返回一段');
	assert.equal(state.turns[1].answer, '');
});

test('Ink 键盘流程支持多行、流式追加、审批和演示回滚', async () => {
	const stdin = new PassThrough();
	stdin.isTTY = true;
	stdin.setRawMode = () => stdin;
	stdin.ref = stdin.unref = () => stdin;
	const stdout = new PassThrough();
	stdout.columns = 90;
	stdout.rows = 30;
	const stderr = new PassThrough();
	stderr.resume();
	let frame = '';
	stdout.on('data', chunk => {frame += chunk.toString();});
	const ui = render(createElement(App), {stdin, stdout, stderr, debug: true, exitOnCtrlC: false, patchConsole: false});
	async function waitFor(text) {
		const end = Date.now() + 2500;
		while (!frame.includes(text) && Date.now() < end) await setTimeout(15);
		assert.ok(frame.includes(text), '终端没有显示 ' + text);
	}
	async function key(text) {stdin.write(text); await setTimeout(55);}
	try {
		await waitFor('输入编程需求');
		await key('第一行');
		await key('\x0f');
		await key('第二行');
		await key('\r');
		await waitFor('已收到请求');
		await waitFor('这条响应由本地演示生成');
		assert.match(frame, /第一行\n.*第二行/);
		await key('/tool demo.txt');
		await key('\r');
		await waitFor('工具权限确认');
		await key('\t');
		await key('\r');
		await waitFor('模拟写入完成');
		await key('/rollback');
		await key('\r');
		await waitFor('已撤销最后一轮演示对话');
		await key('/tool cancel.txt');
		await key('\r');
		await waitFor('write_file · cancel.txt');
		await key('\x03');
		await waitFor('已中断，保留已接收的内容');
	} finally {
		ui.unmount();
	}
});

test('Ink 使用持久任务，断线后按序接续输出，并能审批和停止', async () => {
	assert.ok(session.LocalSessionClient, '缺少本地会话客户端');
	const messages = [{role: 'user', content: '历史提问'}, {role: 'assistant', content: '历史回复'}];
	const events = [];
	const cursors = [];
	const sockets = new Set();
	let active = false;
	let approval = null;
	let requestId;
	const event = (kind, data) => events.push({seq: events.length + 1, run: null, time: '', kind, data});
	const server = createServer(socket => {
		sockets.add(socket);
		socket.on('close', () => sockets.delete(socket));
		let authenticated = false;
		createInterface({input: socket}).on('line', line => {
			const request = JSON.parse(line);
			let result = {ok: true};
			if (!authenticated) {
				authenticated = request.op === 'auth' && request.token === 'fixture-token';
				assert.ok(authenticated);
			} else {
				assert.equal(request.task, 42);
				switch (request.op) {
					case 'snapshot':
						result = {...result, task: {id: 42, title: '会话', project: 'fixture'}, active,
							event_seq: events.length, approval, messages};
						break;
					case 'submit':
						assert.match(request.request_id, /^[0-9a-f-]{36}$/);
						assert.notEqual(request.request_id, requestId);
						requestId = request.request_id;
						active = true;
						messages.push({role: 'user', content: request.prompt});
						event('transport_submitted', {request_id: requestId});
						event('text', '第一段');
						if (request.prompt === '执行任务') {
							event('tool_started', {id: 'read-1', call_id: '1', name: 'read_file', source: '内置'});
							approval = {approval_id: 'fixture-id', description: '写入项目文件\ndemo.txt'};
							event('transport_approval_requested', approval);
						}
						result.duplicate = false;
						break;
					case 'events':
						cursors.push(request.after);
						result.events = events.filter(event => event.seq > request.after);
						break;
					case 'approve':
						assert.equal(request.approval_id, approval.approval_id);
						assert.equal(request.allow, true);
						event('transport_approval_decided', {approval_id: approval.approval_id, allow: true});
						approval = null;
						event('tool_finished', {id: 'read-1', call_id: '1', name: 'read_file', source: '内置',
							status: 'completed', output: '演示内容', duration_ms: 15});
						event('text', '审批通过');
						break;
					case 'stop':
						assert.equal(active, true);
						event('transport_finished', {request_id: requestId, status: '已停止'});
						active = false;
						result.stopped = true;
						break;
					default:
						assert.fail('unexpected request ' + request.op);
				}
			}
			socket.write(JSON.stringify(result) + '\n');
		});
	});
	await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
	const stdin = new PassThrough();
	stdin.isTTY = true;
	stdin.setRawMode = () => stdin;
	stdin.ref = stdin.unref = () => stdin;
	const stdout = new PassThrough();
	stdout.columns = 90;
	stdout.rows = 50;
	const stderr = new PassThrough();
	stderr.resume();
	let frame = '';
	stdout.on('data', chunk => {frame = chunk.toString();});
	function open() {
		const remote = new session.LocalSessionClient(server.address().port, 'fixture-token', 42);
		return render(createElement(App, {remote}), {stdin, stdout, stderr, debug: true,
			exitOnCtrlC: false, patchConsole: false});
	}
	let ui = open();
	async function waitFor(string) {
		const end = Date.now() + 4000;
		while (!frame.includes(string) && Date.now() < end) await setTimeout(15);
		assert.ok(frame.includes(string), '终端没有显示 ' + string + '\n' + frame);
	}
	async function key(text) {stdin.write(text); await setTimeout(55);}
	try {
		await waitFor('历史回复');
		assert.match(frame, /\n {2,}历史提问\n/);
		assert.match(frame, /\n 历史回复\n/);
		await key('执行任务');
		await key('\r');
		await waitFor('demo.txt');
		assert.match(frame, /\n .*工具.*read_file.*开始/);
		await key('y');
		await waitFor('第一段审批通过');
		const beforeDisconnect = events.length;
		for (const socket of sockets) socket.destroy();
		event('text', '重连后续');
		await waitFor('第一段审批通过重连后续');
		assert.ok(cursors.includes(beforeDisconnect));
		await key('\x04');
		await ui.waitUntilExit();
		assert.equal(active, true);
		frame = '';
		ui = open();
		await waitFor('第一段审批通过重连后续');
		assert.match(frame, /\n .*工具.*read_file.*完成/);
		assert.match(frame, /\n 第一段审批通过重连后续\n/);
		messages.push({role: 'assistant', content: '第一段审批通过重连后续'});
		active = false;
		event('transport_finished', {request_id: requestId, status: '已完成'});
		await waitFor('已完成');
		await key('停止任务');
		await key('\r');
		await waitFor('正在响应');
		await key('\x03');
		await waitFor('已停止');
		assert.match(frame, /第一段/);
	} finally {
		ui.unmount();
		for (const socket of sockets) socket.destroy();
		await new Promise(resolve => server.close(resolve));
	}
});
