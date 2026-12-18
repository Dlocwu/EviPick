import { expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { Candidates } from '../src/components/Candidates';
import { parseReply } from '../src/lib/normalize';

it('renders the structured quote, currency, original price and product tags on the card', () => {
  const reply = parseReply({ session_id: 'a'.repeat(32), turn_id: 1, answer: '商品报价', verified: true,
    trace: { recommendations: [{ sku_id: 'offer', title: 'Test headphones', current_price_cents: 7999,
      original_price_cents: 9999, currency: 'USD', condition: 'New', shipping_cost_cents: 0,
      features: ['无线', '降噪'], source: 'ebay_browse_api', shop_name: 'actual-seller' }] } });
  const noop = () => {};
  const html = renderToStaticMarkup(<Candidates reply={reply} mock={false} disabled={false}
    onEvidence={noop} onModel={noop} onCompare={noop} onFollowup={noop} />);
  expect(html).toContain('79.99'); expect(html).toContain('USD'); expect(html).toContain('99.99');
  expect(html).toContain('刊登价'); expect(html).toContain('无线'); expect(html).toContain('降噪');
  expect(html).not.toContain('运费：免费'); expect(html).not.toContain('未返回报价');
});
