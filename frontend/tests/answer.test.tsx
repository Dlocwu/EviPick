import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AnswerText } from '../src/components/AnswerText';
describe('rendering untrusted answers', () => {
  it('discards injected raw HTML instead of executing it', () => {
    const html = renderToStaticMarkup(<AnswerText text={'<script>alert(1)</script>\n<img src="x" onerror="alert(1)">\n\n正常回答'} />);
    expect(html).not.toContain('<script'); expect(html).not.toContain('onerror'); expect(html).toContain('正常回答');
  });
  it('does not render script schemes as clickable links', () => {
    const html = renderToStaticMarkup(<AnswerText text="[点我](javascript:alert%281%29)" />);
    expect(html).not.toContain('href=');
  });
  it('keeps original evidence links accessible with safe new-tab attributes', () => {
    const html = renderToStaticMarkup(<AnswerText text="[商品](https://www.ebay.com/itm/123)" />);
    expect(html).toContain('href="https://www.ebay.com/itm/123"'); expect(html).toContain('noopener noreferrer');
  });
  it('prevents fixture links from implying a real shopping result', () => {
    const html = renderToStaticMarkup(<AnswerText mock text="[示例](https://www.ebay.com/itm/123)" />);
    expect(html).not.toContain('href=');
  });
});
