import {execFileSync, spawnSync} from 'node:child_process';
import {cpSync, mkdirSync, readdirSync, rmSync, statSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {basename, dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const desktop = fileURLToPath(new URL('../', import.meta.url));
const repo = dirname(desktop.replace(/[\\/]$/, ''));
const stage = join(desktop, 'src-tauri', 'target', 'desktop-package');
const runtime = join(stage, 'runtime');
const wheels = join(stage, 'wheels');
const requirements = join(stage, 'requirements.txt');
const windows = process.platform === 'win32';
const mac = process.platform === 'darwin';
const version = '3.13';
const index = ['--default-index', 'https://pypi.org/simple'];

if (!windows && !mac) throw new Error('请在 Windows 或 macOS 上原生构建对应平台的安装包。');

function run(program, args, options = {}) {
  return execFileSync(program, args, {cwd: repo, stdio: 'inherit', ...options});
}

run('uv', ['python', 'install', version, '--no-bin']);
const installed = run('uv', ['python', 'find', version, '--system', '--managed-python', '--no-project',
  '--no-python-downloads'], {stdio: ['ignore', 'pipe', 'inherit'], encoding: 'utf8'}).trim();
rmSync(stage, {recursive: true, force: true});
mkdirSync(wheels, {recursive: true});
cpSync(windows ? dirname(installed) : dirname(dirname(installed)), runtime, {
  recursive: true, dereference: true, filter: path => basename(path) !== '__pycache__',
});
const python = join(runtime, windows ? 'python.exe' : 'bin/python3.13');
const packages = run(python, ['-I', '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'],
  {stdio: ['ignore', 'pipe', 'inherit'], encoding: 'utf8'}).trim();

run('uv', ['export', '--locked', '--no-dev', '--no-emit-project', '--format', 'requirements-txt',
  '--output-file', requirements, '--quiet', ...index]);
run('uv', ['build', '--wheel', '--out-dir', wheels, ...index]);
const wheel = readdirSync(wheels).find(name => name.startsWith('liancode-') && name.endsWith('.whl'));
if (!wheel) throw new Error('构建未生成 LianCode Python wheel。');
run('uv', ['pip', 'install', '--python', python, '--target', packages, '--no-deps', '--only-binary', ':all:', ...index,
  '--requirements', requirements, join(wheels, wheel)]);

const env = {...process.env};
if (mac) {
  env.APPLE_SIGNING_IDENTITY ||= '-';
  for (const key of ['APPLE_ID', 'APPLE_PASSWORD', 'APPLE_TEAM_ID']) {
    if (!env[key]) delete env[key];
  }
  const bin = join(runtime, 'bin');
  for (const path of readdirSync(runtime, {recursive: true}).map(name => join(runtime, name))) {
    if (!statSync(path).isFile() || (!/\.(so|dylib)$/.test(path) && dirname(path) !== bin)) continue;
    const kind = run('file', ['-b', path], {stdio: ['ignore', 'pipe', 'inherit'], encoding: 'utf8'});
    if (kind.includes('Mach-O')) {
      run('codesign', ['--force', '--options', 'runtime', '--sign', env.APPLE_SIGNING_IDENTITY, path]);
    }
  }
}

const fixture = join(stage, 'smoke');
mkdirSync(fixture);
const smoke = spawnSync(python, ['-I', '-B', '-m', 'liancode.agent.sidecar', '--desktop-bridge',
  '--store', join(fixture, 'smoke.db'), '--port', '0'], {cwd: tmpdir(), input: '', env: {
  ...env, LIANCODE_SESSION_TOKEN: 'packaging-smoke', LIANCODE_HARNESS_HOME: fixture,
}, timeout: 30_000, encoding: 'utf8'});
if (smoke.error || smoke.status !== 0) throw new Error(smoke.stderr || String(smoke.error || smoke.status));
const ready = JSON.parse(smoke.stdout);
if (ready.host !== '127.0.0.1' || !Number.isInteger(ready.port)) throw new Error('嵌入式 Sidecar 未启动。');
console.log('嵌入式 Python Sidecar 启动检查通过。');

const args = process.argv.slice(2);
if (args.includes('--runtime-only')) process.exit(0);
const bundles = args.includes('--bundles') ? [] : ['--bundles', windows ? 'nsis,msi' : 'app,dmg'];
const tauri = join(desktop, 'node_modules', '@tauri-apps', 'cli', 'tauri.js');
run(process.execPath, [tauri, 'build', '--config', 'src-tauri/tauri.bundle.conf.json', ...bundles, ...args], {cwd: desktop, env});
