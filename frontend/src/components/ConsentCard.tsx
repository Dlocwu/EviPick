import type { Phase } from '../types';
import { Icon } from './Icon';

const cards: Partial<Record<Phase, { title: string; copy: string; accept: string; reject: string; yes: string; no: string }>> = {
  awaiting_xhs_consent: { title: '把使用体验也纳入考虑？', copy: '经你同意后，研究小红书公开笔记，用于整理使用体验与主要取舍。授权由当前会话管理。', accept: '同意研究公开笔记', reject: '这次先不用', yes: '同意使用小红书研究公开笔记', no: '这次不用小红书' },
  awaiting_xhs_login_consent: { title: '小红书需要登录授权', copy: '当前服务未提供网页二维码登录。可在本机完成小红书 MCP 登录后继续，或跳过该来源。', accept: '已在本机登录，继续', reject: '跳过登录', yes: '同意登录小红书，继续', no: '先不登录小红书' },
  awaiting_commerce_confirmation: { title: '继续查询候选的商品信息？', copy: '将按当前候选查询实际商品源，核对刊登信息。原始币种和价格口径会被保留。', accept: '继续查价', reject: '这次先不查价', yes: '继续查价', no: '先不查价' },
  awaiting_jd_access_consent: { title: '允许访问京东浏览器？', copy: '这是一条实验链路，可能需要你在本机完成登录。遇到验证码或风控时，访问会停止。', accept: '允许访问', reject: '不允许访问', yes: '同意访问京东浏览器', no: '不允许访问京东' },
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
