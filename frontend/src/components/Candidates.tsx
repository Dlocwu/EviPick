import { useState } from 'react';
import type { Candidate, Reply, ResearchModel } from '../types';
import { money, priceLabel, shippingText, sourceLabel } from '../lib/normalize';
import { Icon } from './Icon';

function ProductImage({ url, title }: { url: string; title: string }) {
  const [failed, setFailed] = useState(false);
  return failed ? null : <div className="candidate-media"><img src={url} alt={title} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} /></div>;
}

export function Candidates({ reply, mock, onEvidence, onModel, onCompare, onFollowup, disabled }: {
  reply: Reply; mock: boolean; onEvidence: (candidate: Candidate) => void; onModel: (model: ResearchModel) => void;
  onCompare: (candidates: Candidate[]) => void; onFollowup: (text: string) => void; disabled: boolean;
}) {
  return <>
    {!!reply.models.length && <section className="research-results"><div className="results-label"><strong>公开笔记中的候选</strong><span>内容样本，不代表销量排名</span></div>
      {reply.models.map((model, index) => <article className="model-row" key={model.model}><span className="rank">0{index + 1}</span><div><h3>{model.model}</h3>
        {model.fitReason && <p>{model.fitReason}</p>}{!!model.pros.length && <p>体验要点：{model.pros.join('、')}</p>}{!!model.cons.length && <p>需要留意：{model.cons.join('、')}</p>}
        <button className="text-button" onClick={() => onModel(model)}>查看 {model.urls.length} 条引用<Icon name="arrow" /></button></div></article>)}
    </section>}
    {!!reply.candidates.length && <section className="candidate-results"><div className="results-label"><strong>值得继续看的候选</strong><span>{mock ? '示例数据' : '来自当前商品源'}</span></div>
      <div className="candidates">{reply.candidates.map((candidate, index) => <article className="candidate" key={candidate.id}>
        <div className="candidate-top"><span className="rank">0{index + 1}</span><span className="source-name">{sourceLabel(candidate.source || reply.platform)}</span></div>
        {candidate.imageUrl && !mock && <ProductImage key={candidate.imageUrl} url={candidate.imageUrl} title={candidate.title} />}
        <h3>{candidate.title}</h3><div className="candidate-price"><span className="price-caption">{mock ? '示例价格' : priceLabel({ ...candidate, source: candidate.source || reply.platform })}</span><strong>{money(candidate.priceCents, candidate.currency)}</strong>
          {candidate.originalPriceCents !== undefined && candidate.priceCents !== undefined && candidate.originalPriceCents > candidate.priceCents && <del>{money(candidate.originalPriceCents, candidate.currency)}</del>}</div>
        <p className="candidate-detail">{candidate.condition || '成色未返回'}<br />{shippingText(candidate)}{candidate.shopName && <><br />卖家：{candidate.shopName}</>}</p>
        <button className="secondary" onClick={() => onEvidence({ ...candidate, source: candidate.source || reply.platform })}>来源与详情<Icon name="arrow" /></button>
      </article>)}</div>
      <p className="result-note">{reply.candidates.every(item => item.priceCents === undefined)
        ? '本轮未取得可展示的报价，可以继续查询价格或查看原始商品页面。'
        : '保留原币种与商品成色。刊登价不等于包含运费与税费的最终到手价。'}</p>
      <div className="button-row">{reply.candidates.length > 1 && <button className="secondary" onClick={() => onCompare(reply.candidates.map(candidate => ({ ...candidate, source: candidate.source || reply.platform })))}>并排查看候选</button>}
        <button className="secondary" disabled={disabled} onClick={() => onFollowup('这几个候选分别有什么取舍？')}>解释选择的取舍</button></div>
    </section>}
  </>;
}
