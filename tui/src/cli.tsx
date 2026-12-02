import {render} from 'ink';
import {parseArgs} from 'node:util';
import {App} from './app.js';
import {LocalSessionClient} from './session.js';

try {
	const {values} = parseArgs({options: {port: {type: 'string'}, task: {type: 'string'}, help: {type: 'boolean'}}});
	if (values.help) {
		console.log('npm start 启动演示；npm start -- --port <端口> --task <任务ID> 连接本机会话。');
		console.log('连接使用 LIANCODE_SESSION_TOKEN。Ctrl+D 断开界面，Esc 停止任务。');
	} else {
		let remote: LocalSessionClient | undefined;
		if (values.port !== undefined || values.task !== undefined) {
			const port = Number(values.port);
			const task = Number(values.task);
			const token = process.env.LIANCODE_SESSION_TOKEN;
			if (!Number.isInteger(port) || port < 1 || port > 65535 || !Number.isSafeInteger(task) || task < 1)
				throw new Error('连接本机会话需要有效的 --port 和 --task。');
			if (!token) throw new Error('请设置环境变量 LIANCODE_SESSION_TOKEN。');
			remote = new LocalSessionClient(port, token, task);
		}
		if (!process.stdin.isTTY || !process.stdout.isTTY) throw new Error('LianCode TUI 需要交互式终端。');
		await render(<App remote={remote}/>, {exitOnCtrlC: false}).waitUntilExit();
	}
} catch (error) {
	console.error(error instanceof Error ? error.message : String(error));
	process.exitCode = 1;
}
