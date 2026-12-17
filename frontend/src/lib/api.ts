import type { ChatJob, Monitor, PriceHistory, Readiness, Reply } from '../types';
import { cents, parseReply, parseSnapshot, record, string, strings } from './normalize';

export class ApiError extends Error {
  constructor(public code: string, public status = 0) { super(code); }
}
export async function request(path: string, options: RequestInit = {}, timeoutMs = 15000): Promise<unknown> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (options.signal?.aborted) controller.abort();
  options.signal?.addEventListener('abort', abort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  try {
    const response = await fetch(`/api${path}`, { ...options, signal: controller.signal,
      headers: { 'Content-Type': 'application/json', ...options.headers } });
    let raw: unknown;
    try { raw = await response.json(); } catch { throw new ApiError('INVALID_RESPONSE', response.status); }
    if (!response.ok) throw new ApiError(string(record(record(raw).error).code) || 'SERVER_ERROR', response.status);
    return raw;
  } catch (error) {
    if (timedOut) throw new ApiError('TIMEOUT');
    if (controller.signal.aborted) throw new ApiError('ABORTED');
    if (error instanceof ApiError) throw error;
    throw new ApiError('NETWORK_ERROR');
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener('abort', abort);
  }
}
function checkedReply(raw: unknown): Reply {
  try { return parseReply(raw); } catch { throw new ApiError('INVALID_RESPONSE'); }
}
function parseJob(raw: unknown): ChatJob {
  const value = record(raw);
  if (typeof value.job_id !== 'string' || !/^[a-f0-9]{32}$/.test(value.job_id) ||
      typeof value.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(value.session_id) ||
      !['queued', 'running', 'complete', 'failed'].includes(String(value.status))) throw new ApiError('INVALID_RESPONSE');
  return { id: value.job_id, sessionId: value.session_id, status: value.status as ChatJob['status'],
    stage: string(value.stage) || 'queued', result: value.result ? checkedReply(value.result) : undefined,
    errorCode: string(record(value.error).code) };
}
function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new ApiError('ABORTED')); return; }
    const abort = () => { clearTimeout(timer); signal?.removeEventListener('abort', abort); reject(new ApiError('ABORTED')); };
    const timer = setTimeout(() => { signal?.removeEventListener('abort', abort); resolve(); }, ms);
    signal?.addEventListener('abort', abort, { once: true });
  });
}
export const api = {
  async submitChat(message: string, sessionId: string | undefined, requestId: string, signal?: AbortSignal): Promise<ChatJob> {
    return parseJob(await request('/v1/chat/jobs', { method: 'POST', signal,
      body: JSON.stringify({ message, request_id: requestId, ...(sessionId ? { session_id: sessionId } : {}) }) }));
  },
  async job(id: string, signal?: AbortSignal): Promise<ChatJob> {
    return parseJob(await request(`/v1/jobs/${encodeURIComponent(id)}`, { signal }));
  },
  async waitJob(initial: ChatJob, signal?: AbortSignal, progress?: (job: ChatJob) => void): Promise<Reply> {
    let job = initial;
    const started = Date.now();
    while (true) {
      progress?.(job);
      if (job.status === 'complete') { if (!job.result) throw new ApiError('INVALID_RESPONSE'); return job.result; }
      if (job.status === 'failed') throw new ApiError(job.errorCode || 'JOB_FAILED');
      if (Date.now() - started > 120000) throw new ApiError('TIMEOUT');
      await pause(700, signal);
      job = await api.job(job.id, signal);
    }
  },
  async notifications(signal?: AbortSignal) {
    const value = record(await request('/v1/notifications', { signal }));
    if (!Array.isArray(value.notifications)) throw new ApiError('INVALID_RESPONSE');
    return value.notifications.map(raw => {
      const item = record(raw);
      return { id: string(item.notification_id) || '', title: string(item.title) || '商品', currency: string(item.currency),
        currentPriceCents: cents(item.current_price_cents), targetPriceCents: cents(item.target_price_cents) };
    }).filter(item => item.id);
  },
  async acknowledgeNotification(id: string) { await request(`/v1/notifications/${encodeURIComponent(id)}/read`, { method: 'POST' }); },
  async memories() {
    const value = record(await request('/v1/memories'));
    if (!Array.isArray(value.memories)) throw new ApiError('INVALID_RESPONSE');
    return value.memories.map(raw => { const item = record(raw); return { id: string(item.memory_id) || '', content: string(item.content) || '' }; }).filter(item => item.id);
  },
  async forgetMemory(id: string) { await request(`/v1/memories/${encodeURIComponent(id)}`, { method: 'DELETE' }); },
  async readiness(signal?: AbortSignal): Promise<Readiness> {
    const value = record(await request('/ready', { signal }));
    if (!string(value.status) || !string(value.data_source)) throw new ApiError('INVALID_RESPONSE');
    const identity = record(await request('/v1/me', { signal }));
    if (typeof identity.authenticated !== 'boolean' || (identity.authenticated && !string(identity.user_id))) throw new ApiError('INVALID_RESPONSE');
    return { status: String(value.status), dataSource: String(value.data_source), userId: string(identity.user_id) || 'anonymous' };
  },
  async chat(message: string, sessionId?: string, signal?: AbortSignal) {
    const value = await request('/v1/chat', { method: 'POST', signal,
      body: JSON.stringify({ message, ...(sessionId ? { session_id: sessionId } : {}) }) }, 120000);
    try { return parseReply(value); } catch { throw new ApiError('INVALID_RESPONSE'); }
  },
  async session(sessionId: string, signal?: AbortSignal) {
    try { return parseSnapshot(await request(`/v1/sessions/${encodeURIComponent(sessionId)}`, { signal })); }
    catch (error) { if (error instanceof ApiError) throw error; throw new ApiError('INVALID_RESPONSE'); }
  },
  async deleteSession(sessionId: string) {
    await request(`/v1/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
  },
  async monitors(signal?: AbortSignal): Promise<Monitor[]> {
    const value = record(await request('/v1/monitors', { signal }));
    if (!Array.isArray(value.monitors)) throw new ApiError('INVALID_RESPONSE');
    return value.monitors.map(raw => {
      const item = record(raw);
      if (!string(item.monitor_id)) throw new ApiError('INVALID_RESPONSE');
      return { id: String(item.monitor_id), skuId: string(item.sku_id) || '', title: string(item.title) || '未命名商品',
        status: string(item.status) || 'unknown', currentPriceCents: cents(item.current_price_cents),
        targetPriceCents: cents(item.target_price_cents), currency: string(item.currency),
        lastCheckedAt: string(item.last_checked_at), lastError: string(item.last_error),
        platform: string(item.platform), marketplaceId: string(item.marketplace_id), priceScope: string(item.price_scope) };
    });
  },
  async cancelMonitor(id: string) {
    await request(`/v1/monitors/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },
  async history(skuId: string, signal?: AbortSignal, scope?: Monitor): Promise<PriceHistory> {
    const params = new URLSearchParams({ days: '180' });
    if (scope) for (const [key, value] of Object.entries({ currency: scope.currency, platform: scope.platform, marketplace_id: scope.marketplaceId, price_scope: scope.priceScope })) {
      if (value !== undefined) params.set(key, value);
    }
    const value = record(await request(`/v1/prices/${encodeURIComponent(skuId)}/history?${params}`, { signal }));
    if (!Array.isArray(value.points)) throw new ApiError('INVALID_RESPONSE');
    return { skuId, currency: string(value.currency), quality: string(record(value.summary).history_quality) || 'unknown',
      points: value.points.flatMap(raw => {
        const point = record(raw);
        const amount = cents(point.last_price_cents);
        return string(point.date) && amount !== undefined ? [{ date: String(point.date), priceCents: amount, sources: strings(point.sources) }] : [];
      }) };
  },
};
export function errorMessage(error: unknown): string {
  const code = error instanceof ApiError ? error.code : '';
  const messages: Record<string, string> = {
    JOB_TIMEOUT: '研究超过处理时限，已停止本次任务。可以恢复会话查看已保存的结果。',
    JOB_INTERRUPTED: '服务重启中断了任务。为避免重复操作，系统没有自动重跑，请恢复会话核对结果。',
    JOB_FAILED: '本次研究未完成，请恢复会话核对结果后重试。',
    JOB_NOT_FOUND: '任务记录已不可用，请恢复会话查看已保存的回答。',
    JOB_CAPACITY: '当前研究任务较多，请稍后重试。',
    REQUEST_CONFLICT: '这个会话已有任务，或请求编号已被使用，请先恢复会话。',
    USER_AUTH_REQUIRED: '需要用户身份，请在服务端或网关配置对应的用户令牌。',
    MEMORY_UNAVAILABLE: '当前服务尚未启用长期记忆存储。',
    MEMORY_READ_FAILED: '暂时无法读取长期记忆，请稍后重试。',
    MEMORY_DELETE_FAILED: '长期记忆删除失败，请稍后重试。',
    NETWORK_ERROR: '暂时无法连接服务，请检查后端是否启动，再尝试连接。',
    INVALID_RESPONSE: '服务没有返回可用的数据，请检查后端或代理配置。',
    TIMEOUT: '等待回复超时。后台可能仍在处理，可先恢复会话查看结果。',
    ABORTED: '已停止等待。后台可能仍在处理，可恢复会话查看结果。',
    UNAUTHORIZED: '服务鉴权失败，请在服务端配置 EVIPICK_API_KEY 后重启前端。',
    SESSION_NOT_FOUND: '这个会话已经过期或被删除。你仍可查看本机记录，并开启新的决策。',
    MONITOR_UNAVAILABLE: '当前服务尚未启用价格观察存储。',
    HISTORY_UNAVAILABLE: '当前服务尚未启用价格历史存储。',
    INTERNAL_ERROR: '服务处理失败。请稍后恢复会话或开启新的决策。',
    READINESS_FAILED: '暂时无法检查服务状态，请稍后重试连接。',
    SESSION_READ_FAILED: '暂时无法读取服务端会话，请稍后重试恢复。',
    SESSION_DELETE_FAILED: '服务端会话删除失败，请稍后重试。',
    MONITOR_READ_FAILED: '暂时无法读取价格观察任务，请稍后刷新列表。',
    MONITOR_CANCEL_FAILED: '价格观察任务取消失败，请稍后重试。',
    INVALID_REQUEST: '需求未被服务接受，请调整输入内容后重试。',
    MONITOR_NOT_FOUND: '这个观察任务已被删除或取消，请刷新列表。',
  };
  return messages[code] || '操作暂时未完成，请稍后重试。';
}
