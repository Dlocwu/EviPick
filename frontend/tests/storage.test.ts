import { describe, expect, it } from 'vitest';
import type { Conversation } from '../src/types';
import { loadConversations, saveConversations } from '../src/lib/storage';

const conversation: Conversation = { id: 'local-1', mode: 'api', dataSource: 'mock_ebay', sessionId: 'a'.repeat(32), title: '耳机研究',
  createdAt: '2026-10-08T00:00:00Z', updatedAt: '2026-10-08T00:00:00Z', phase: 'idle',
  turns: [{ id: 'turn-1', user: '预算1000元的耳机', createdAt: '2026-10-08T00:00:00Z', status: 'pending' }] };
function memory() { let value = ''; return { setItem: (_key: string, text: string) => { value = text; }, getItem: () => value }; }
describe('local session recovery', () => {
  it('converts a pending turn to interrupted on reload, without automatically resending it', () => {
    const storage = memory(); saveConversations([conversation], storage);
    const loaded = loadConversations(storage)[0];
    expect(loaded.turns[0].status).toBe('interrupted'); expect(loaded.sessionId).toBe(conversation.sessionId); expect(loaded.turns[0].user).toBe(conversation.turns[0].user);
  });
  it('retains the mock provenance when service configuration changes', () => {
    const storage = memory(); saveConversations([conversation], storage); expect(loadConversations(storage)[0].dataSource).toBe('mock_ebay');
  });
  it('keeps live and demo records separate', () => {
    const storage = memory(); saveConversations([conversation, { ...conversation, id: 'demo-1', mode: 'demo' }], storage);
    expect(loadConversations(storage).map(item => item.mode)).toEqual(['api', 'demo']);
  });
  it('retains the candidate quote, seller and shipping metadata across reloads', () => {
    const storage = memory();
    const data = { ...conversation, turns: [{ ...conversation.turns[0], status: 'complete' as const, reply: {
      sessionId: 'a'.repeat(32), turnId: 1, answer: '报价', verified: true, phase: 'idle' as const,
      candidates: [{ id: 'offer', title: '耳机', priceCents: 7999, currency: 'USD', originalPriceCents: 9999,
        shippingCostCents: 500, shippingCurrency: 'USD', shopName: 'seller', imageUrl: 'https://i.ebayimg.com/item.jpg' }],
      models: [], features: [], issues: [], sources: [], errors: [],
    } }] };
    saveConversations([data], storage);
    expect(loadConversations(storage)[0].turns[0].reply?.candidates[0]).toMatchObject(data.turns[0].reply.candidates[0]);
  });
  it('tolerates corrupt local JSON', () => expect(loadConversations({ getItem: () => '{invalid' })).toEqual([]));
  it('tolerates disabled browser storage', () => {
    expect(loadConversations({ getItem: () => { throw new Error('SecurityError'); } })).toEqual([]);
    expect(saveConversations([conversation], { setItem: () => { throw new Error('QuotaExceededError'); } })).toBe(false);
  });
  it('does not restore unsafe links from edited browser storage', () => {
    const data = { ...conversation, turns: [{ ...conversation.turns[0], status: 'complete', reply: { sessionId: 'a'.repeat(32), turnId: 1, answer: '答案', candidates: [{ title: '商品', url: 'javascript:alert(1)' }] } }] };
    const loaded = loadConversations({ getItem: () => JSON.stringify([data]) });
    expect(loaded[0].turns[0].reply?.candidates[0].url).toBeUndefined();
  });
});

it('preserves the recovery key and accepted job after a reload', () => {
  const values = new Map<string, string>();
  const memory = { getItem: (key: string) => values.get(key) || null, setItem: (key: string, value: string) => { values.set(key, value); } };
  const conversation = { id: 'local', title: '恢复研究', mode: 'api' as const, createdAt: '', updatedAt: '', phase: 'idle' as const,
    turns: [{ id: 'turn', user: '研究手机', createdAt: '', status: 'pending' as const, requestId: 'request-123456789', jobId: 'c'.repeat(32), stage: 'researching' }] };
  expect(saveConversations([conversation], memory)).toBe(true);
  const restored = loadConversations(memory)[0].turns[0];
  expect(restored.status).toBe('interrupted');
  expect(restored.requestId).toBe('request-123456789');
  expect(restored.jobId).toBe('c'.repeat(32));
});
