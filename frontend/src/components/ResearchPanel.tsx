import type { Phase, Reply } from '../types';
import { sourceLabel } from '../lib/normalize';

const steps = [
  ['理解你的需求', '用途、预算，还有你最在意的事'],
  ['研究使用体验', '经你授权，查看公开内容的体验与取舍'],
  ['寻找商品信息', '查询刊登信息与可追溯链接'],
  ['形成有依据的建议', '给出候选，说明理由和证据缺口'],
];
export function ResearchPanel({ reply, phase, busy, source, mock }: { reply?: Reply; phase: Phase; busy: boolean; source: string; mock: boolean }) {
  const xhsUsed = reply?.sources.some(tool => tool.startsWith('xhs_')) || !!reply?.models.length;
  const commerceUsed = reply?.sources.some(tool => tool.startsWith('commerce_')) || !!reply?.candidates.length;
  const active = busy ? -1 : phase === 'awaiting_xhs_consent' || phase === 'awaiting_xhs_login_consent' ? 1
    : phase === 'awaiting_commerce_confirmation' ? 2 : reply?.verified && phase === 'idle' && (commerceUsed || xhsUsed) ? 3 : 0;
  return <aside className="research-panel" aria-label="研究路径">
    <section><div className="panel-header">一次有依据的决策<span>THE PROCESS</span></div>
      <p className="panel-intro">{busy ? '正在等待服务回复，完成后展示研究结果。' : '你提供需求，我们把研究路径理清楚。'}</p>
      <div className="steps">{steps.map(([title, copy], index) => <div className={`step ${index === active ? 'active' : ''}`} key={title}>
        <div className="step-num">{index + 1}</div><div><strong>{title}</strong><p>{copy}</p></div>
      </div>)}</div>
    </section>
    <section className="source-block"><div className="panel-header">本次研究来源</div>
      <div className="source-row"><div><b>{source}</b><small>商品与刊登信息</small></div><span className="source-label">{mock ? '示例' : commerceUsed ? '已查询' : '待查询'}</span></div>
      <div className="source-row"><div><b>小红书</b><small>公开笔记与使用体验</small></div><span className="source-label pending">{mock ? '未查询' : xhsUsed ? '已查询' : phase === 'awaiting_xhs_consent' ? '待授权' : '未使用'}</span></div>
      {reply?.platform && <p className="panel-intro">本轮平台：{sourceLabel(reply.platform)}</p>}
      {!!reply?.errors.length && <p className="panel-warning">部分来源未取得结果，建议以已返回的证据为准。</p>}
    </section>
    <div className="quote"><div className="quote-mark">“</div><p>少一点信息噪声，<br />多一点选择的把握。</p><small>A LITTLE MORE CERTAINTY.</small></div>
  </aside>;
}
