import { Icon } from './Icon';

export const scenarios = [
  { number: '01', title: '让通勤，安静一点', subtitle: '找一副适合每天戴的耳机', label: '探索耳机', message: '想买一副适合每天通勤的降噪耳机，比较在意长时间佩戴舒适。' },
  { number: '02', title: '工作的好搭档', subtitle: '选一台轻便、够用的电脑', label: '挑选电脑', message: '想选一台适合日常办公的轻薄本，主要写文档、开会，经常需要带出门。' },
  { number: '03', title: '把旅途留下来', subtitle: '寻找第一台旅行相机', label: '研究相机', message: '想买第一台旅行相机，希望容易上手，带着旅行不要太重。' },
];
export function Welcome({ onSelect }: { onSelect: (message: string) => void }) {
  return <div className="welcome"><div className="eyebrow">THINK BEFORE YOU BUY</div>
    <h1>买之前，<br /><em>一起想清楚。</em></h1>
    <p className="intro">说说你想买什么，以及它会怎样融入你的生活。<br />我们帮你梳理需求、研究体验，再寻找有出处的商品信息。</p>
    <div className="start-hint"><span>从一个真实的需求开始</span><span>或试试这些场景 ↓</span></div>
    <div className="scenario-grid">{scenarios.map(scenario => <button className="scenario" key={scenario.number} onClick={() => onSelect(scenario.message)}>
      <span className="number">{scenario.number}</span><strong>{scenario.title}</strong><small>{scenario.subtitle}</small>
      <span className="scenario-bottom">{scenario.label}<Icon name="arrow" /></span>
    </button>)}</div>
  </div>;
}
