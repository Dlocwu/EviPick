import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError, errorMessage, request } from '../src/lib/api';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
describe('API transport', () => {
  it('continues the exact server session through the same-origin proxy', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ session_id: 'a'.repeat(32), turn_id: 2, answer: '真实服务回复', verified: true })));
    vi.stubGlobal('fetch', fetcher);
    const reply = await api.chat('继续查价', 'a'.repeat(32));
    expect(reply.turnId).toBe(2);
    expect(fetcher.mock.calls[0][0]).toBe('/api/v1/chat');
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ message: '继续查价', session_id: 'a'.repeat(32) });
    expect(fetcher.mock.calls[0][1].headers.Authorization).toBeUndefined();
  });
  it('never automatically retries write requests on network failure', async () => {
    const fetcher = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    vi.stubGlobal('fetch', fetcher);
    await expect(api.chat('创建价格观察')).rejects.toMatchObject({ code: 'NETWORK_ERROR' });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it('cancels the local wait without reporting server cancellation', async () => {
    vi.stubGlobal('fetch', vi.fn((_url, options) => new Promise((_resolve, reject) => options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))))));
    const controller = new AbortController();
    const promise = api.chat('研究耳机', undefined, controller.signal);
    const assertion = expect(promise).rejects.toMatchObject({ code: 'ABORTED' });
    controller.abort(); await assertion;
    expect(errorMessage(new ApiError('ABORTED'))).toContain('后台可能仍在处理');
  });
  it('uses an explicit timeout and does not repeat the POST', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn((_url, options) => new Promise((_resolve, reject) => options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))));
    vi.stubGlobal('fetch', fetcher);
    const promise = request('/v1/chat', { method: 'POST' }, 50);
    const assertion = expect(promise).rejects.toMatchObject({ code: 'TIMEOUT' });
    await vi.advanceTimersByTimeAsync(50); await assertion;
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it('preserves server authorization failures', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED' } }), { status: 401 })));
    await expect(api.monitors()).rejects.toMatchObject({ code: 'UNAUTHORIZED', status: 401 });
  });
  it('rejects a proxy HTML response instead of displaying it as an answer', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>Bad proxy</html>', { status: 502 })));
    await expect(api.chat('你好')).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  });
});

describe('durable research jobs', () => {
  const baseJob = { job_id: 'c'.repeat(32), session_id: 'a'.repeat(32), status: 'running', stage: 'researching' };
  it('submits a stable idempotency key and obtains the first session immediately', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(baseJob), { status: 202 }));
    vi.stubGlobal('fetch', fetcher);
    const job = await api.submitChat('研究耳机', undefined, 'request-123456789');
    expect(job.sessionId).toBe('a'.repeat(32));
    expect(fetcher.mock.calls[0][0]).toBe('/api/v1/chat/jobs');
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ message: '研究耳机', request_id: 'request-123456789' });
  });
  it('polls progress without issuing another POST', async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...baseJob, status: 'complete', stage: 'complete',
      result: { session_id: 'a'.repeat(32), turn_id: 1, answer: '结果', verified: true } })));
    vi.stubGlobal('fetch', fetcher);
    const progress = vi.fn();
    const pending = api.waitJob({ id: baseJob.job_id, sessionId: baseJob.session_id, status: 'running', stage: 'researching' }, undefined, progress);
    await vi.advanceTimersByTimeAsync(700);
    expect((await pending).answer).toBe('结果');
    expect(fetcher.mock.calls[0][0]).toBe(`/api/v1/jobs/${baseJob.job_id}`);
    expect(fetcher.mock.calls[0][1].method).toBeUndefined();
    expect(progress.mock.calls.map(([job]) => job.stage)).toEqual(['researching', 'complete']);
  });
  it('stopping a poll keeps the server job resumable', async () => {
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const controller = new AbortController();
    const pending = api.waitJob({ id: baseJob.job_id, sessionId: baseJob.session_id, status: 'running', stage: 'researching' }, controller.signal);
    const assertion = expect(pending).rejects.toMatchObject({ code: 'ABORTED' });
    controller.abort(); await assertion;
    expect(fetcher).not.toHaveBeenCalled();
  });
  it('reports a server deadline as terminal instead of polling forever', async () => {
    await expect(api.waitJob({ id: baseJob.job_id, sessionId: baseJob.session_id, status: 'failed', stage: 'failed', errorCode: 'JOB_TIMEOUT' }))
      .rejects.toMatchObject({ code: 'JOB_TIMEOUT' });
  });
  it('requests history with the monitor currency and market', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ currency: 'USD', points: [], summary: { history_quality: 'no_data' } })));
    vi.stubGlobal('fetch', fetcher);
    const history = await api.history('v1|1|0', undefined, { id: 'id', skuId: 'v1|1|0', title: 'item', status: 'active', currency: 'USD', platform: 'ebay', marketplaceId: 'EBAY_US', priceScope: 'listing_price' });
    expect(fetcher.mock.calls[0][0]).toContain('currency=USD&platform=ebay&marketplace_id=EBAY_US&price_scope=listing_price');
    expect(history.currency).toBe('USD');
  });
});
