import { describe, expect, it } from 'vitest';
import { candidates, money, parseReply, parseSnapshot, safeUrl, shippingText } from '../src/lib/normalize';

const payload = { session_id: 'a'.repeat(32), turn_id: 1, answer: '刊登价 USD 100.00，仅用于测试文本。', verified: true,
  trace: { goal: { currency: 'CNY' }, recommendations: [{ sku_id: '1', title: '来自接口的商品', material_url: 'https://www.ebay.com/itm/123?foo=bar' }] } };
describe('evidence boundaries', () => {
  it('does not infer a quote, currency or condition from answer text or goal preferences', () => {
    const item = parseReply(payload).candidates[0];
    expect(item.priceCents).toBeUndefined(); expect(item.currency).toBeUndefined(); expect(item.condition).toBeUndefined();
  });
  it('displays structured quote fields from the matching candidate without a unit conversion error', () => {
    const item = parseReply({ ...payload, trace: { recommendations: [{ sku_id: 'offer', title: '耳机',
      current_price_cents: 7999, original_price_cents: 9999, currency: 'USD', condition: 'New',
      shipping_cost_cents: 500, shipping_currency: 'USD', shop_name: '真实卖家', img_url: 'https://i.ebayimg.com/item.jpg',
      observed_at: '2026-10-08T12:00:00Z', source: 'ebay_browse_api' }] } }).candidates[0];
    expect(money(item.priceCents, item.currency)).toContain('79.99');
    expect(money(item.priceCents, item.currency)).toContain('USD');
    expect(item.originalPriceCents).toBe(9999); expect(item.shippingCostCents).toBe(500);
    expect(item.shopName).toBe('真实卖家'); expect(item.imageUrl).toContain('ebayimg.com');
  });
  it('displays a free-shipping amount of zero', () => expect(shippingText({ id: '1', title: '商品', shippingCostCents: 0 })).toBe('运费：免费'));
  it('hides shipping when its currency is missing instead of showing a warning', () => expect(shippingText({ id: '1', title: '商品', currency: 'USD', shippingCostCents: 500 })).toBe(''));
  it('retains original source URLs without rebuilding affiliate or query parameters', () => {
    const url = 'https://www.ebay.com/itm/123?q=耳机&tracking=a%2fb';
    expect(safeUrl(url)).toBe(url);
  });
  it.each(['javascript:alert(1)', 'data:text/html,test', 'file:///etc/passwd', '/admin', 'https://user:secret@www.ebay.com', 'https://example.invalid/a'])('rejects unsafe or fixture URLs: %s', url => expect(safeUrl(url)).toBeUndefined());
  it('does not label bare prices as RMB', () => expect(money(10000)).toContain('币种未返回'));
  it('retains source currency', () => expect(money(10000, 'USD')).toContain('USD'));
  it('renders zero rather than treating it as a missing price', () => expect(money(0, 'USD')).toContain('0.00'));
  it('ignores malformed recommendations and limits valid candidates to three', () => expect(candidates([null, {}, ...Array.from({ length: 6 }, (_, index) => ({ title: `商品 ${index}` }))])).toHaveLength(3));
  it('rejects responses missing session identity', () => expect(() => parseReply({ ...payload, session_id: 'not-a-session' })).toThrow());
  it('rejects responses missing answer text', () => expect(() => parseReply({ ...payload, answer: null })).toThrow());
  it('does not treat string flags as successful verification', () => expect(parseReply({ ...payload, verified: 'true' }).verified).toBe(false));
  it('does not display planned or failed tool calls as returned evidence', () => {
    expect(parseReply({ ...payload, trace: { tools: ['zhihu_search_feeds'], execution_errors: { zhihu_search: 'failed' } } }).sources).toEqual([]);
  });
  it('reports the tools actually present in evidence', () => {
    expect(parseReply({ ...payload, trace: { evidence: { tools: { search: 'commerce_search', memory: 'memory_recall' } } } }).sources).toEqual(['commerce_search']);
  });
});
describe('conversation permissions', () => {
  it('maps the current zhihu consent response to an authorization state', () => {
    expect(parseReply({ ...payload, trace: { llm: { clarification: 'shopping_profile_and_zhihu_consent' } } }).phase).toBe('awaiting_zhihu_consent');
  });
  it('retains explicit platform confirmation', () => {
    expect(parseReply({ ...payload, trace: { workflow_stage: 'awaiting_platform_confirmation', proposed_platform: 'ebay' } }).proposedPlatform).toBe('ebay');
  });
  it('uses server context when reading a resumed session', () => {
    const snapshot = parseSnapshot({ session_id: 'a'.repeat(32), context: { phase: 'awaiting_zhihu_consent' }, turns: [{ turn_id: 1, user: '需求', assistant: '需要授权' }] });
    expect(snapshot.phase).toBe('awaiting_zhihu_consent'); expect(snapshot.turns[0].assistant).toBe('需要授权');
  });
});
