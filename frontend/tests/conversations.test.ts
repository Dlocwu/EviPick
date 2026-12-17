import { describe, expect, it } from 'vitest';
import type { Conversation, Snapshot } from '../src/types';
import { belongsToUser, reconcile } from '../src/lib/conversations';
const sessionId = 'a'.repeat(32);
const old: Conversation = { id: 'local', sessionId, mode: 'api', title: '耳机', phase: 'idle', createdAt: '', updatedAt: '',
  turns: [ { id: 'one', turnId: 1, user: '继续', answer: '第一次回复', status: 'complete', createdAt: '' },
    { id: 'two', turnId: 2, user: '继续', status: 'interrupted', createdAt: '' } ] };
const snapshot: Snapshot = { sessionId, phase: 'idle', candidates: [], models: [],
  turns: [{ turnId: 1, user: '继续', assistant: '第一次回复', createdAt: '' }] };
describe('resuming ambiguous requests', () => {
  it('keeps a running request unresolved when the server still only returns older turns', () => {
    const value = reconcile(old, snapshot); expect(value.turns.at(-1)?.status).toBe('interrupted');
  });
  it('does not mistake an older identical message for the interrupted request', () => {
    expect(reconcile(old, snapshot).turns).toHaveLength(2);
  });
  it('replaces the interrupted request only when its exact turn is available', () => {
    const value = reconcile(old, { ...snapshot, turns: [...snapshot.turns, { turnId: 2, user: '继续', assistant: '第二次回复', createdAt: '' }] });
    expect(value.turns).toHaveLength(2); expect(value.turns[1].status).toBe('complete'); expect(value.turns[1].answer).toBe('第二次回复');
  });
  it('does not invent a verification result for a recovered response', () => {
    expect(reconcile(old, snapshot).turns[0].reply?.verified).toBeNull();
  });
  it('restores candidate evidence and consent state from the server snapshot', () => {
    const value = reconcile(old, { ...snapshot, phase: 'awaiting_commerce_confirmation', candidates: [{ id: 'candidate', title: '返回的商品' }] });
    expect(value.phase).toBe('awaiting_commerce_confirmation'); expect(value.turns[0].reply?.candidates[0].title).toBe('返回的商品');
  });
  it('refreshes a cached title-only card with newly available server quote metadata', () => {
    const reply = { sessionId, turnId: 1, answer: '第一次回复', verified: true, phase: 'idle' as const,
      candidates: [{ id: 'offer', title: '耳机' }], models: [], features: [], issues: [], errors: [], sources: [] };
    const cached = { ...old, turns: [{ ...old.turns[0], reply }] };
    const updated = reconcile(cached, { ...snapshot, candidates: [{ id: 'offer', title: '耳机', priceCents: 7999, currency: 'USD' }] });
    expect(updated.turns[0].reply?.candidates[0].priceCents).toBe(7999);
    expect(updated.turns[0].reply?.verified).toBe(true);
  });
  it('replaces cached unrelated cards with the corrected server candidates', () => {
    const reply = { sessionId, turnId: 1, answer: '第一次回复', verified: true, phase: 'idle' as const,
      candidates: [{ id: 'phone', title: 'iPhone' }, { id: 'headphones', title: '耳机' }],
      models: [], features: [], issues: [], errors: [], sources: [] };
    const cached = { ...old, turns: [{ ...old.turns[0], reply }] };
    const updated = reconcile(cached, { ...snapshot, candidates: [{ id: 'laptop', title: '轻薄笔记本电脑' }] });
    expect(updated.turns[0].reply?.candidates).toEqual([{ id: 'laptop', title: '轻薄笔记本电脑' }]);
  });
  it('removes stale cards when the server reports no valid candidates', () => {
    const reply = { sessionId, turnId: 1, answer: '第一次回复', verified: true, phase: 'idle' as const,
      candidates: [{ id: 'phone', title: 'iPhone' }], models: [], features: [], issues: [], errors: [], sources: [] };
    const cached = { ...old, turns: [{ ...old.turns[0], reply }] };
    expect(reconcile(cached, snapshot).turns[0].reply?.candidates).toEqual([]);
  });
  it('does not append prior shopping cards to a cached reply with no candidates', () => {
    const reply = { sessionId, turnId: 1, answer: '第一次回复', verified: true, phase: 'idle' as const,
      candidates: [], models: [], features: [], issues: [], errors: [], sources: [] };
    const cached = { ...old, turns: [{ ...old.turns[0], reply }] };
    expect(reconcile(cached, { ...snapshot, candidates: [{ id: 'prior', title: '之前的候选' }] }).turns[0].reply?.candidates).toEqual([]);
  });
});


it('keeps cached research isolated while the active user is loading or changes', () => {
  expect(belongsToUser(old, 'api', undefined)).toBe(false);
  expect(belongsToUser(old, 'api', 'anonymous')).toBe(true);
  expect(belongsToUser(old, 'api', 'alice')).toBe(false);
  const owned = { ...old, userId: 'alice' };
  expect(belongsToUser(owned, 'api', 'alice')).toBe(true);
  expect(belongsToUser(owned, 'api', 'bob')).toBe(false);
});
