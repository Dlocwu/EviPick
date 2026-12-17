import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const directory = fileURLToPath(new URL('..', import.meta.url));
const backend = spawn(process.env.EVIPICK_PYTHON || 'python3', ['-u', 'scripts/demo_backend.py'], { cwd: directory, stdio: ['ignore', 'pipe', 'inherit'] });
let frontend;
let stopping = false;
const timeout = setTimeout(() => { console.error('演示服务未能及时启动。'); shutdown(1); }, 15000);
function shutdown(code = 0) {
  if (stopping) return;
  stopping = true;
  clearTimeout(timeout);
  frontend?.kill('SIGTERM');
  backend.kill('SIGTERM');
  process.exitCode = code;
}
backend.on('error', () => { console.error('无法启动 Python；请安装 Python 3.9+，或设置 EVIPICK_PYTHON。'); shutdown(1); });
backend.on('exit', code => shutdown(code || 0));
const lines = createInterface({ input: backend.stdout });
let first = true;
lines.on('line', line => {
  if (!first) { console.log(line); return; }
  first = false;
  let port;
  try { port = JSON.parse(line).port; } catch { console.error('演示服务返回了无效启动信息。'); shutdown(1); return; }
  if (!Number.isInteger(port) || port <= 0 || port > 65535) { shutdown(1); return; }
  clearTimeout(timeout);
  console.log('EviPick 本机演示：Mock 商品数据，无 LLM 或外部平台调用。');
  frontend = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', '5173', '--strictPort'], {
    cwd: directory, stdio: 'inherit', env: { ...process.env, EVIPICK_API_URL: `http://127.0.0.1:${port}`, EVIPICK_API_KEY: '', EVIPICK_USER_TOKEN: '' },
  });
  frontend.on('error', () => { console.error('无法启动前端；请先运行 npm install --prefix frontend。'); shutdown(1); });
  frontend.on('exit', code => shutdown(code || 0));
});
process.on('SIGINT', () => shutdown());
process.on('SIGTERM', () => shutdown());
