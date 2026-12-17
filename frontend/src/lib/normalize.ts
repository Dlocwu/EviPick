import type { Candidate, Phase, Reply, ResearchModel, Snapshot } from '../types';

export function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}
export function string(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value : undefined;
}
export function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string').slice(0, 30) : [];
}
export function cents(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}
export function safeUrl(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  try {
    const url = new URL(value);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password ||
      url.hostname.endsWith('.invalid') || url.hostname === 'example.com') return undefined;
    return value;
  } catch { return undefined; }
}
const phases: Phase[] = ['idle', 'awaiting_clarification', 'awaiting_xhs_consent',
  'awaiting_xhs_login_consent', 'awaiting_platform_confirmation',
  'awaiting_commerce_confirmation', 'awaiting_jd_access_consent'];
export function phase(value: unknown): Phase {
  return phases.includes(value as Phase) ? value as Phase : 'idle';
}
export function candidates(value: unknown): Candidate[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((raw, index) => {
    const item = record(raw);
    const title = string(item.title);
    if (!title) return [];
    return [{ id: string(item.sku_id) || `candidate-${index}`, title,
      url: safeUrl(item.material_url || item.source_url), priceCents: cents(item.current_price_cents),
      originalPriceCents: cents(item.original_price_cents), shippingCostCents: cents(item.shipping_cost_cents),
      shippingCurrency: string(item.shipping_currency), imageUrl: safeUrl(item.img_url),
      shopName: string(item.shop_name), priceScope: string(item.price_scope),
      currency: string(item.currency), condition: string(item.condition),
      observedAt: string(item.observed_at), source: string(item.source) }];
  }).slice(0, 3);
}
export function models(value: unknown): ResearchModel[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap(raw => {
    const item = record(raw);
    const name = string(item.model);
    if (!name) return [];
    return [{ model: name, fitReason: string(item.fit_reason), pros: strings(item.pros),
      cons: strings(item.cons), urls: strings(item.evidence_urls).flatMap(url => safeUrl(url) ? [safeUrl(url)!] : []) }];
  }).slice(0, 3);
}
export function parseReply(raw: unknown): Reply {
  const data = record(raw);
  if (typeof data.session_id !== 'string' || !/^[a-f0-9]{32}$/i.test(data.session_id) ||
    typeof data.answer !== 'string' || !Number.isInteger(data.turn_id) || Number(data.turn_id) < 1) {
    throw new Error('INVALID_RESPONSE');
  }
  const trace = record(data.trace);
  const goal = record(trace.goal);
  const llm = record(trace.llm);
  const evidenceTools = Object.values(record(record(trace.evidence).tools)).filter((value): value is string => typeof value === 'string');
  let nextPhase = phase(trace.workflow_stage);
  if (nextPhase === 'idle') {
    if (['xhs_consent_required', 'shopping_profile_and_xhs_consent'].includes(String(llm.clarification))) nextPhase = 'awaiting_xhs_consent';
    else if (['shopping_details_required', 'shopping_budget_required', 'shopping_preference_required', 'planner_clarification', 'result_review'].includes(String(llm.clarification))) nextPhase = 'awaiting_clarification';
  }
  return { sessionId: data.session_id, turnId: Number(data.turn_id), answer: data.answer,
    verified: data.verified === true, phase: nextPhase, candidates: candidates(trace.recommendations),
    models: models(trace.xhs_models), platform: string(goal.platform), features: strings(goal.features),
    issues: Array.isArray(data.issues) ? data.issues.map(issue => string(record(issue).code)).filter((item): item is string => !!item) : [],
    sources: evidenceTools.filter(tool => tool.startsWith('commerce_') || tool.startsWith('xhs_')),
    errors: Object.keys(record(trace.execution_errors)), proposedPlatform: string(trace.proposed_platform) };
}
export function parseSnapshot(raw: unknown): Snapshot {
  const data = record(raw);
  if (typeof data.session_id !== 'string' || !/^[a-f0-9]{32}$/i.test(data.session_id) || !Array.isArray(data.turns)) throw new Error('INVALID_RESPONSE');
  const context = record(data.context);
  return { sessionId: data.session_id, phase: phase(context.phase),
    candidates: candidates(context.last_recommendations), models: models(context.xhs_models),
    platform: string(context.platform), proposedPlatform: string(context.proposed_platform),
    turns: data.turns.map(raw => {
      const turn = record(raw);
      if (typeof turn.user !== 'string' || typeof turn.assistant !== 'string' || !Number.isInteger(turn.turn_id)) throw new Error('INVALID_RESPONSE');
      return { turnId: Number(turn.turn_id), user: turn.user, assistant: turn.assistant, createdAt: string(turn.created_at) || new Date().toISOString() };
    }) };
}
export function money(value?: number, currency?: string): string {
  if (value === undefined) return '未返回报价';
  if (!currency || !/^[A-Z]{3}$/.test(currency)) return `${(value / 100).toFixed(2)}（币种未返回）`;
  try { return new Intl.NumberFormat('zh-CN', { style: 'currency', currency, currencyDisplay: 'code' }).format(value / 100); }
  catch { return `${currency} ${(value / 100).toFixed(2)}`; }
}
export function sourceLabel(source?: string): string {
  if (source === 'ebay_browse_api' || source === 'ebay') return 'eBay';
  if (source === 'mock_jd' || source === 'demo') return '示例数据';
  if (source?.includes('jd') || source === 'browser' || source === 'hybrid') return '京东 · 实验来源';
  if (source === 'xhs') return '小红书';
  return source ? '当前商品源' : '待确认来源';
}
export function priceLabel(candidate: Candidate): string {
  if (candidate.source === 'mock_jd' || candidate.source === 'mock' || candidate.source === 'demo') return '示例价格';
  if (candidate.source?.includes('ant_planet') || candidate.priceScope?.includes('reference')) return '参考价';
  if (candidate.source?.includes('ebay') || candidate.priceScope?.includes('listing_price')) return '刊登价';
  if (candidate.priceScope?.includes('search_page')) return '搜索页展示价';
  return '当前报价';
}
export function shippingText(candidate: Candidate): string {
  if (candidate.shippingCostCents === undefined) return '运费未返回';
  if (candidate.shippingCostCents === 0) return '运费：免费';
  return `运费：${money(candidate.shippingCostCents, candidate.shippingCurrency)}`;
}
