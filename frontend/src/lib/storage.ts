import type { Conversation, Mode, Reply, Turn } from '../types';
import { cents, phase, record, safeImageUrl, safeUrl, string, strings } from './normalize';

const KEY = 'evipick.conversations.v1';
const ACTIVE_KEY = 'evipick.active.v1';
export const SETTINGS_KEY = 'evipick.preferences.v1';
function storedReply(value: unknown): Reply | undefined {
  const reply = record(value);
  if (!string(reply.sessionId) || typeof reply.answer !== 'string' || !Number.isInteger(reply.turnId)) return undefined;
  return { sessionId: String(reply.sessionId), turnId: Number(reply.turnId), answer: reply.answer,
    verified: typeof reply.verified === 'boolean' ? reply.verified : null, phase: phase(reply.phase), features: strings(reply.features),
    issues: strings(reply.issues), sources: strings(reply.sources), errors: strings(reply.errors),
    platform: string(reply.platform), proposedPlatform: string(reply.proposedPlatform),
    candidates: Array.isArray(reply.candidates) ? reply.candidates.slice(0, 3).flatMap(raw => {
      const item = record(raw);
      if (!string(item.title)) return [];
      return [{ id: string(item.id) || String(item.title), title: String(item.title), url: safeUrl(item.url),
        priceCents: cents(item.priceCents), currency: string(item.currency), condition: string(item.condition),
        features: strings(item.features),
        originalPriceCents: cents(item.originalPriceCents), shippingCostCents: cents(item.shippingCostCents),
        shippingCurrency: string(item.shippingCurrency), imageUrl: safeImageUrl(item.imageUrl),
        shopName: string(item.shopName), priceScope: string(item.priceScope),
        observedAt: string(item.observedAt), source: string(item.source) }];
    }) : [],
    models: Array.isArray(reply.models) ? reply.models.slice(0, 3).flatMap(raw => {
      const item = record(raw);
      if (!string(item.model)) return [];
      return [{ model: String(item.model), fitReason: string(item.fitReason), pros: strings(item.pros),
        cons: strings(item.cons), urls: strings(item.urls).flatMap(url => safeUrl(url) ? [safeUrl(url)!] : []) }];
    }) : [],
  };
}
export function loadConversations(storage?: Pick<Storage, 'getItem'>): Conversation[] {
  try {
    const raw: unknown = JSON.parse((storage || globalThis.localStorage)?.getItem(KEY) || '[]');
    if (!Array.isArray(raw)) return [];
    return raw.slice(0, 50).flatMap(value => {
      const item = record(value);
      if (!string(item.id) || !string(item.title) || !['api', 'demo'].includes(String(item.mode)) || !Array.isArray(item.turns)) return [];
      const turns: Turn[] = item.turns.slice(-30).flatMap(value => {
        const turn = record(value);
        if (!string(turn.id) || typeof turn.user !== 'string') return [];
        const status: Turn['status'] = ['complete', 'error', 'interrupted'].includes(String(turn.status)) ? turn.status as Turn['status'] : 'interrupted';
        return [{ id: String(turn.id), user: turn.user, answer: typeof turn.answer === 'string' ? turn.answer : undefined,
          turnId: typeof turn.turnId === 'number' ? turn.turnId : undefined, status,
          requestId: string(turn.requestId), requestSessionId: string(turn.requestSessionId), jobId: string(turn.jobId), stage: string(turn.stage),
          reply: storedReply(turn.reply), createdAt: string(turn.createdAt) || '',
          error: status === 'interrupted' ? '上次等待已中断，后台可能已完成，可恢复会话查看。' : string(turn.error) }];
      });
      const sessionId = string(item.sessionId);
      return [{ id: String(item.id), userId: string(item.userId), mode: item.mode as Mode, dataSource: string(item.dataSource), title: String(item.title),
        sessionId: sessionId && /^[a-f0-9]{32}$/i.test(sessionId) ? sessionId : undefined,
        createdAt: string(item.createdAt) || '', updatedAt: string(item.updatedAt) || '', turns,
        phase: phase(item.phase), expired: item.expired === true }];
    });
  } catch { return []; }
}
export function saveConversations(items: Conversation[], storage?: Pick<Storage, 'setItem'>): boolean {
  try { const target = storage || globalThis.localStorage; target?.setItem(KEY, JSON.stringify(items.slice(0, 50).map(item => ({ ...item, turns: item.turns.slice(-30) })))); return !!target; }
  catch { return false; }
}
export function activeId(mode: Mode): string | null {
  try { return string(record(JSON.parse(localStorage.getItem(ACTIVE_KEY) || '{}'))[mode]) || null; } catch { return null; }
}
export function saveActive(mode: Mode, id: string | null) {
  try { const values = record(JSON.parse(localStorage.getItem(ACTIVE_KEY) || '{}')); localStorage.setItem(ACTIVE_KEY, JSON.stringify({ ...values, [mode]: id })); } catch { /* The conversation still works without local persistence. */ }
}
export function preferences(): { mode: Mode; theme: 'light' | 'dark' } {
  try {
    const value = record(JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'));
    return { mode: value.mode === 'demo' ? 'demo' : 'api',
      theme: value.theme === 'dark' ? 'dark' : value.theme === 'light' ? 'light' : window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light' };
  } catch { return { mode: 'api', theme: 'light' }; }
}
export function savePreferences(mode: Mode, theme: string) {
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify({ mode, theme })); } catch { /* Nonessential preferences. */ }
}
