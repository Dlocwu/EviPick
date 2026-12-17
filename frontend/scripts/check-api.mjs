import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';

const base = process.env.EVIPICK_TEST_URL || 'http://127.0.0.1:5173';
const url = new URL(base);
assert(['127.0.0.1', 'localhost'].includes(url.hostname), 'This check only supports a local fixture service.');
async function request(path, method = 'GET', body) {
  const response = await fetch(`${base}/api${path}`, { method, headers: { 'Content-Type': 'application/json' },
    ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(15000) });
  assert(response.ok, `${method} ${path}: ${response.status}`);
  return response.json();
}
const ready = await request('/ready');
assert.equal(ready.data_source, 'mock_ebay', 'Refusing to send fixture writes to a real data source. Start npm run dev:demo.');
const page = await fetch(base);
assert.equal(page.status, 200);
assert((await page.text()).includes('id="root"'));
let session;
let monitorSession;
let monitorId;
try {
  const submission = { message: '预算1000元，推荐降噪蓝牙耳机', request_id: randomUUID() };
  let job = await request('/v1/chat/jobs', 'POST', submission);
  session = job.session_id;
  const repeated = await request('/v1/chat/jobs', 'POST', submission);
  assert.equal(job.job_id, repeated.job_id, 'An idempotent retry created a second research job.');
  const deadline = Date.now() + 15000;
  while (['queued', 'running'].includes(job.status) && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 100));
    job = await request(`/v1/jobs/${job.job_id}`);
  }
  assert.equal(job.status, 'complete');
  const reply = job.result;
  session = reply.session_id;
  assert.match(session, /^[a-f0-9]{32}$/);
  assert.equal(typeof reply.answer, 'string');
  assert(reply.trace.recommendations.length > 0);
  assert.equal(typeof reply.trace.recommendations[0].current_price_cents, 'number', 'Structured quote was lost before reaching the frontend.');
  const snapshot = await request(`/v1/sessions/${session}`);
  assert.equal(snapshot.turns.length, 1);
  assert.equal(snapshot.context.last_recommendations[0].current_price_cents, reply.trace.recommendations[0].current_price_cents);
  const continued = await request('/v1/chat', 'POST', { session_id: session, message: '第一个现在能买吗？' });
  assert.equal(continued.session_id, session);
  assert.equal(continued.turn_id, 2);
  const monitorReply = await request('/v1/chat', 'POST', { message: '机械键盘降到600元提醒我' });
  monitorSession = monitorReply.session_id;
  const monitors = await request('/v1/monitors');
  const monitor = monitors.monitors.find(item => item.target_price_cents === 60000);
  assert(monitor, 'The fixture monitor was not created.');
  monitorId = monitor.monitor_id;
  const history = await request(`/v1/prices/${encodeURIComponent(monitor.sku_id)}/history?days=180`);
  assert(Array.isArray(history.points));
  await request(`/v1/monitors/${monitorId}`, 'DELETE');
  monitorId = undefined;
  assert.equal(monitor.currency, 'CNY');
  const triggered = await request('/v1/chat/jobs', 'POST', { message: '机械键盘降到1000元提醒我', request_id: randomUUID() });
  let triggeredJob = triggered;
  const triggerDeadline = Date.now() + 15000;
  while (['queued', 'running'].includes(triggeredJob.status) && Date.now() < triggerDeadline) {
    await new Promise(resolve => setTimeout(resolve, 100));
    triggeredJob = await request(`/v1/jobs/${triggeredJob.job_id}`);
  }
  try {
    assert.equal(triggeredJob.status, 'complete');
    const notifications = await request('/v1/notifications');
    assert(notifications.notifications.length > 0, 'A triggered monitor has no durable notification.');
    for (const event of notifications.notifications) await request(`/v1/notifications/${event.notification_id}/read`, 'POST');
    assert.equal((await request('/v1/notifications')).notifications.length, 0);
    const tasks = await request('/v1/monitors');
    for (const task of tasks.monitors.filter(item => item.target_price_cents === 100000)) await request(`/v1/monitors/${task.monitor_id}`, 'DELETE');
  } finally { await request(`/v1/sessions/${triggered.session_id}`, 'DELETE'); }
  console.log('API proxy integration passed: durable jobs, request deduplication, continuation, recovery, monitor currency, price history, notification acknowledgement.');
} finally {
  if (monitorId) await request(`/v1/monitors/${monitorId}`, 'DELETE');
  if (session) await request(`/v1/sessions/${session}`, 'DELETE');
  if (monitorSession) await request(`/v1/sessions/${monitorSession}`, 'DELETE');
}
