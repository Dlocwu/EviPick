import type { Phase } from '../types';
import { Icon } from './Icon';

const cards: Partial<Record<Phase, { title: string; copy: string; accept: string; reject: string; yes: string; no: string }>> = {
  awaiting_zhihu_consent: { title: '把使用体验也纳入考虑？', copy: '经你同意后，研究知乎公开问答，用于整理使用体验与主要取舍。授权由当前会话管理。', accept: '同意研究公开问答', reject: '这次先不用', yes: '同意使用知乎研究公开问答', no: '这次不用知乎' },
  awaiting_commerce_confirmation: { title: '继续查询候选的商品信息？', copy: '将按当前候选查询 eBay 商品源，核对刊登信息。原始币种和价格口径会被保留。', accept: '继续查价', reject: '这次先不查价', yes: '继续查价', no: '先不查价' },
  awaiting_platform_confirmation: { title: '确认使用当前可用商品源', copy: '你要求的平台与当前服务可用来源不同。确认后才会切换，具体来源以助手上方说明为准。', accept: '确认切换来源', reject: '保留原平台', yes: '同意切换到当前可用平台', no: '不同意切换平台' },
};
export function ConsentCard({ phase, onSend, disabled }: { phase: Phase; onSend: (message: string) => void; disabled: boolean }) {
  const card = cards[phase];
  if (!card) return null;
  return <section className="consent"><div className="consent-heading"><Icon name="shield" /><strong>{card.title}</strong></div>
    <p>{card.copy}</p><div className="button-row"><button className="primary" disabled={disabled} onClick={() => onSend(card.yes)}>{card.accept}</button>
      <button className="secondary" disabled={disabled} onClick={() => onSend(card.no)}>{card.reject}</button></div>
  </section>;
}
