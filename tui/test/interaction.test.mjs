import assert from 'node:assert/strict';
import {createServer} from 'node:net';
import {createInterface} from 'node:readline';
import {PassThrough} from 'node:stream';
import {setTimeout} from 'node:timers/promises';
import test from 'node:test';
import {createElement} from 'react';
import {render} from 'ink';
import {App} from '../dist/app.js';
import {LocalSessionClient} from '../dist/session.js';

async function waitUntil(check, message) {
	const end = Date.now() + 2200;
	while (!check() && Date.now() < end) await setTimeout(15);
	assert.ok(check(), message());
}

function terminal(t, props, rows = 24) {
	const stdin = new PassThrough();
	stdin.isTTY = true;
	stdin.setRawMode = stdin.ref = stdin.unref = () => stdin;
	const stdout = new PassThrough();
	stdout.columns = 90;
	stdout.rows = rows;
	const stderr = new PassThrough();
	stderr.resume();
	let frame = '';
	stdout.on('data', chunk => {frame = chunk.toString();});
	const ui = render(createElement(App, props), {stdin, stdout, stderr, debug: true,
		exitOnCtrlC: false, patchConsole: false});
	t.after(() => ui.unmount());
	return {
		key: async value => {stdin.write(value); await setTimeout(55);},
		waitFor: text => waitUntil(() => frame.includes(text), () => '终端没有显示 ' + text + '\n' + frame),
		frame: () => frame,
		resize: (columns, rows) => {
			stdout.columns = columns;
			stdout.rows = rows;
			stdout.emit('resize');
		},
	};
}

async function sessionServer(t, handle) {
	const sockets = new Set();
	const server = createServer(socket => {
		sockets.add(socket);
		socket.on('close', () => sockets.delete(socket));
		let authenticated = false;
		createInterface({input: socket}).on('line', line => {
			const request = JSON.parse(line);
			if (!authenticated) {
				assert.deepEqual(request, {op: 'auth', token: 'fixture-token'});
				authenticated = true;
				socket.write('{"ok":true}\n');
			} else {
				socket.write(JSON.stringify({ok: true, ...handle(request)}) + '\n');
			}
		});
	});
	await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
	t.after(() => {
		for (const socket of sockets) socket.destroy();
		return new Promise(resolve => server.close(resolve));
	});
	return new LocalSessionClient(server.address().port, 'fixture-token', 42);
}

test('Ink 运行中可展开思考并排队或转向，空闲后能进入分支', async t => {
	let active = true;
	let events = [{seq: 1, kind: 'reasoning_delta', data: {text: '正在比对两种方案', elapsed_ms: 1200}}];
	const requests = [];
	const remote = await sessionServer(t, request => {
		if (request.op === 'events') return {events: events.filter(event => event.seq > request.after)};
		if (request.op === 'snapshot') return {
			active: request.task === 42 && active, approval: null, message_ids: [15, 16],
			messages: [{role: 'user', content: '原始任务'}, {role: 'assistant', content: '原始回复'}],
		};
		requests.push(request);
		if (request.op === 'branch') return {task: {id: 43, project: 'fixture', title: '分支'}, prompt: null};
		return {};
	});
	const ui = terminal(t, {remote}, 45);
	await ui.waitFor('思考中');
	assert.doesNotMatch(ui.frame(), /正在比对两种方案/);
	await ui.key('/thinking');
	await ui.key('\r');
	await ui.waitFor('正在比对两种方案');
	await ui.key('下一轮处理');
	await ui.key('\r');
	await ui.key('/steer 改为只读');
	await ui.key('\r');
	await waitUntil(() => requests.length === 2, () => JSON.stringify(requests));
	assert.deepEqual(requests, [
		{op: 'queue', prompt: '下一轮处理', task: 42},
		{op: 'steer', prompt: '改为只读', task: 42},
	]);
	active = false;
	events = [...events, {seq: 2, kind: 'transport_finished', data: {status: '已完成'}}];
	await ui.waitFor('已完成');
	await ui.key('/fork 1');
	await ui.key('\r');
	await ui.waitFor('任务 43');
	assert.deepEqual(requests[2], {op: 'branch', message_id: 16, mode: 'fork', task: 42});
});

test('光标按字素移动和删除，多行粘贴与快捷换行插入光标', async t => {
	let prompt;
	const ui = terminal(t, {stream: async function* (value) {prompt = value; yield '收到草稿';}});
	await ui.waitFor('输入编程需求');
	await ui.key('甲👩‍💻乙');
	await ui.key('\x1b[D');
	await ui.key('\x7f');
	await ui.key('\x1b[200~丙\r\n丁\x1b[201~');
	assert.equal(prompt, undefined);
	await ui.key('\x0f');
	await ui.key('戊');
	await ui.key('\r');
	await ui.waitFor('收到草稿');
	assert.equal(prompt, '甲丙\n丁\n戊乙');
});

test('PageUp 和 PageDown 在窗口缩放后仍能翻阅消息', async t => {
	const ui = terminal(t, {stream: async function* () {
		yield Array.from({length: 30}, (_, index) => '历史行' + String(index).padStart(2, '0')).join('\n');
	}});
	await ui.waitFor('输入编程需求');
	await ui.key('显示长回复');
	await ui.key('\r');
	await ui.waitFor('历史行29');
	assert.doesNotMatch(ui.frame(), /历史行00/);
	await ui.key('\x1b[5~');
	assert.doesNotMatch(ui.frame(), /历史行29/);
	await ui.key('\x1b[5~');
	await ui.waitFor('历史行00');
	ui.resize(42, 22);
	await ui.waitFor('历史行00');
	await ui.key('\x1b[6~');
	await ui.key('\x1b[6~');
	await ui.waitFor('历史行29');
});

test('审批界面默认拒绝，支持本次批准及后端提供的本轮同文件同类批准', async t => {
	let number = 1;
	const decisions = [];
	const remote = await sessionServer(t, request => {
		if (request.op === 'events') return {events: request.after < number
			? [{seq: number, kind: 'transport_approval_requested', data: null}] : []};
		if (request.op === 'snapshot') return {task: {id: 42, title: '审批会话', project: 'fixture'},
			active: number <= 3, event_seq: number, messages: [],
			approval: number <= 3 ? {approval_id: 'approval-' + number, description: 'write_file\nfile-' + number + '\n写入文件',
				can_reuse: number >= 2} : null};
		assert.equal(request.op, 'approve');
		decisions.push(request);
		number++;
		return {};
	});
	const ui = terminal(t, {remote});
	await ui.waitFor('file-1');
	assert.doesNotMatch(ui.frame(), /本轮同文件同类批准/);
	await ui.key('\x19');
	assert.deepEqual(decisions, []);
	await ui.key('\x1b[5~');
	await ui.key('\r');
	await ui.waitFor('file-2');
	assert.match(ui.frame(), /本轮同文件同类批准/);
	await ui.key('y');
	await ui.waitFor('file-3');
	await ui.key('\t');
	await ui.key('\t');
	await ui.key('\r');
	await ui.waitFor('输入编程需求');
	assert.deepEqual(decisions, [
		{op: 'approve', approval_id: 'approval-1', allow: false, task: 42},
		{op: 'approve', approval_id: 'approval-2', allow: true, task: 42},
		{op: 'approve', approval_id: 'approval-3', allow: true, reuse: true, task: 42},
	]);
});

test('切换持久任务会脱离正在运行的旧任务，并重新加载目标历史', async t => {
	const requests = [];
	const remote = await sessionServer(t, request => {
		requests.push(request);
		if (request.op === 'list_tasks') return {tasks: [
			{id: 42, title: '当前任务', project: 'fixture'},
			{id: 56, title: '目标任务', project: 'fixture'},
		]};
		const old = request.task === 42;
		if (request.op === 'events') return {events: []};
		assert.equal(request.op, 'snapshot');
		return {task: {id: request.task, title: old ? '当前任务' : '目标任务', project: 'fixture'},
			active: old, event_seq: 0, approval: null,
			messages: [{role: 'user', content: old ? '旧任务内容' : '目标任务的聊天历史'}]};
	});
	const ui = terminal(t, {remote});
	await ui.waitFor('旧任务内容');
	await ui.key('\x14');
	await ui.waitFor('目标任务');
	await ui.key('\x1b[B');
	await ui.key('\r');
	await ui.waitFor('目标任务的聊天历史');
	assert.doesNotMatch(ui.frame(), /旧任务内容/);
	assert.ok(requests.some(request => request.op === 'list_tasks'));
	assert.ok(requests.every(request => request.op !== 'stop'));
	await ui.key('/sessions');
	await ui.key('\r');
	await ui.waitFor('当前任务');
	await ui.key('\x1b[A');
	await ui.key('\r');
	await ui.waitFor('旧任务内容');
});
