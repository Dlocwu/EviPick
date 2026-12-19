import type { Candidate, Phase, QuickReplies, Reply, ResearchModel, Snapshot } from '../types';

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
const productImagePattern = /^\/products\/[a-z0-9-]+\.(?:jpg|jpeg|png|webp)$/i;
export function safeImageUrl(value: unknown): string | undefined {
  if (typeof value === 'string' && productImagePattern.test(value)) return value;
  return safeUrl(value);
}
const phases: Phase[] = ['idle', 'awaiting_clarification', 'awaiting_zhihu_consent',
  'awaiting_platform_confirmation', 'awaiting_commerce_confirmation'];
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
      shippingCurrency: string(item.shipping_currency), imageUrl: safeImageUrl(item.img_url),
      shopName: string(item.shop_name), priceScope: string(item.price_scope),
      currency: string(item.currency), condition: string(item.condition), features: strings(item.features),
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
export function quickReplies(value: unknown): QuickReplies | undefined {
  const data = record(value);
  const kind = string(data.kind);
  if (kind === 'cold_start_questions' && Array.isArray(data.questions)) {
    const questions = data.questions.flatMap(raw => {
      const item = record(raw);
      const id = string(item.id);
      const question = string(item.question);
      const options = (Array.isArray(item.options) ? item.options : []).flatMap(rawOption => {
        if (typeof rawOption === 'string') return rawOption ? [{ label: rawOption }] : [];
        const option = record(rawOption);
        const label = string(option.label);
        return label ? [{ label, subtitle: string(option.subtitle) || undefined }] : [];
      });
      return id && question && options.length ? [{ id, question, options }] : [];
    });
    return questions.length ? { kind, questions } : undefined;
  }
  if (kind === 'persona_selection' && Array.isArray(data.options)) {
    const options = data.options.flatMap((raw, index) => {
      const item = record(raw);
      const reply = string(item.reply);
      if (!reply) return [];
      const matchScore = typeof item.match_score === 'number' && Number.isFinite(item.match_score) ? item.match_score : undefined;
      return [{ index: Number.isInteger(item.index) ? Number(item.index) : index + 1,
        personaId: string(item.persona_id), name: string(item.name), tagline: string(item.tagline),
        catchphrase: string(item.catchphrase), avatar: string(item.avatar), tags: strings(item.tags),
        dominantDimension: string(item.dominant_dimension), matchScore, reply }];
    });
    return options.length ? { kind, options } : undefined;
  }
  return undefined;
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
  const persona = record(trace.persona);
  const evidenceTools = Object.values(record(record(trace.evidence).tools)).filter((value): value is string => typeof value === 'string');
  let nextPhase = phase(trace.workflow_stage);
  if (nextPhase === 'idle') {
    if (['zhihu_consent_required', 'shopping_profile_and_zhihu_consent'].includes(String(llm.clarification))) nextPhase = 'awaiting_zhihu_consent';
    else if (['shopping_details_required', 'shopping_budget_required', 'shopping_preference_required', 'planner_clarification', 'result_review'].includes(String(llm.clarification))) nextPhase = 'awaiting_clarification';
  }
  return { sessionId: data.session_id, turnId: Number(data.turn_id), answer: data.answer,
    verified: data.verified === true, phase: nextPhase, candidates: candidates(trace.recommendations),
    models: models(trace.zhihu_models), platform: string(goal.platform), features: strings(goal.features),
    issues: Array.isArray(data.issues) ? data.issues.map(issue => string(record(issue).code)).filter((item): item is string => !!item) : [],
    sources: evidenceTools.filter(tool => tool.startsWith('commerce_') || tool.startsWith('zhihu_')),
    errors: Object.keys(record(trace.execution_errors)), proposedPlatform: string(trace.proposed_platform),
    personaName: string(persona.name), personaId: string(persona.persona_id), quickReplies: quickReplies(trace.quick_replies) };
}
export function parseSnapshot(raw: unknown): Snapshot {
  const data = record(raw);
  if (typeof data.session_id !== 'string' || !/^[a-f0-9]{32}$/i.test(data.session_id) || !Array.isArray(data.turns)) throw new Error('INVALID_RESPONSE');
  const context = record(data.context);
  return { sessionId: data.session_id, phase: phase(context.phase),
    candidates: candidates(context.last_recommendations), models: models(context.zhihu_models),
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
  if (source === 'demo') return '演示';
  if (source === 'mock_ebay' || source === 'mock') return 'Mock';
  if (source === 'ebay_browse_api' || source === 'ebay') return '商品库';
  if (source === 'zhihu') return '口碑库';
  return source ? '商品来源' : '待确认来源';
}

const PRODUCT_KEYWORDS = [
  '降噪耳机', '蓝牙耳机', '头戴耳机', '无线耳机', '耳机', '拍照手机', '手机',
  '轻薄本', '游戏本', '笔记本', '平板', '微单相机', '相机', '镜头', '机械键盘',
  '键盘', '显示器', '智能手表', '手表', '音箱', '充电宝', '扫地机器人', '吹风机',
  '电动牙刷', '咖啡机',
];

const FEATURE_WORDS = ['拍照', '影像', '降噪', '轻薄', '游戏', '办公', '续航', '便携', '静音', '旅行', '入门'];

export function shortSearchTitle(message: string): string {
  const text = String(message || '').replace(/\s+/g, ' ').trim();
  if (!text) return '新对话';
  let budget = '';
  const range = text.match(/(\d+(?:\.\d+)?)\s*[-~到]\s*(\d+(?:\.\d+)?)\s*(千|万|元|块)/);
  if (range) {
    budget = `${range[1]}-${range[2]}${range[3] === '块' ? '元' : range[3]}`;
  } else {
    const match = text.match(/(?:预算|价位|价格|大概|左右|不超过|控制在)?\s*(\d+(?:\.\d+)?)\s*(千|万|k|K|w|W|元|块)/);
    if (match) {
      const value = Number(match[1]);
      const unit = match[2].toLowerCase();
      let amount = value;
      if (unit === '千' || unit === 'k') amount = value * 1000;
      else if (unit === '万' || unit === 'w') amount = value * 10000;
      budget = `${Math.round(amount)}元`;
    }
  }
  let product = PRODUCT_KEYWORDS.find(word => text.includes(word)) || '';
  const feature = FEATURE_WORDS.find(word => text.includes(word)) || '';
  if ((product === '蓝牙耳机' || product === '无线耳机') && feature === '降噪') product = '降噪耳机';
  if (!product) {
    const cleaned = text
      .replace(/预算[^，,。；;]*/g, '')
      .replace(/^(?:我想|想|要|准备|打算|帮我|请|给我)+/, '')
      .replace(/^买(?:一[部副台个款把])?/, '')
      .split(/[，,。；;！!？?\n]/)[0]
      .trim();
    product = cleaned.slice(0, 10);
  }
  if (!product) product = '购物需求';
  const prefix = feature && !product.includes(feature) ? feature : '';
  return `${budget}${prefix}${product}`;
}
export function priceLabel(candidate: Candidate): string {
  if (candidate.source === 'mock_ebay' || candidate.source === 'mock' || candidate.source === 'demo') return '示例价格';
  if (candidate.source?.includes('ebay') || candidate.priceScope?.includes('listing_price')) return '刊登价';
  return '当前报价';
}
export function shippingText(candidate: Candidate): string {
  if (candidate.shippingCostCents === undefined) return '';
  if (candidate.shippingCostCents === 0) return '运费：免费';
  if (!candidate.shippingCurrency) return '';
  return `运费：${money(candidate.shippingCostCents, candidate.shippingCurrency)}`;
}
