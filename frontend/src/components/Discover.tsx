import { Icon } from './Icon';

export const scenarios = [
  { id: 'phone', label: '3000 元以内的拍照手机', category: '手机', hint: '拍照、续航、预算', title: '3000 元以内的拍照手机', subtitle: '主要拍人像和旅行，重点看拍照和续航', message: '预算3000元，想买一部拍照好一点的手机，平时主要拍人像和旅行。' },
  { id: 'earphone', label: '通勤降噪耳机怎么选？', category: '耳机', hint: '降噪、佩戴、音质', title: '通勤降噪耳机', subtitle: '每天通勤戴，重点看降噪和佩戴舒适度', message: '想买一副适合每天通勤的降噪耳机，比较在意长时间佩戴舒适。' },
  { id: 'laptop', label: '5000 元以内轻薄本推荐', category: '笔记本', hint: '办公、轻薄、续航', title: '5000 元以内的轻薄本', subtitle: '写文档、开会、经常带出门，重点看重量和续航', message: '预算5000元，想买一台日常办公用的轻薄本，主要写文档和开会，经常带出门。' },
  { id: 'camera', label: '第一台旅行相机买什么？', category: '相机', hint: '旅行、入门、画质', title: '入门旅行相机', subtitle: '轻便、好上手，预算 5000 元左右', message: '预算5000元左右，想买第一台旅行相机，希望轻便好上手。' },
  { id: 'tablet', label: '2000 元左右的平板', category: '平板', hint: '追剧、看资料、预算', title: '追剧学习平板', subtitle: '平时追剧和看资料用，预算 2000 元左右', message: '想买一台平时追剧和看资料用的平板，预算2000元左右。' },
  { id: 'keyboard', label: '500 元左右的机械键盘', category: '键盘', hint: '办公、游戏、预算', title: '办公游戏机械键盘', subtitle: '办公和游戏都能用，预算 500 元左右', message: '想买一把办公和游戏都能用的机械键盘，预算500元左右。' },
];

const categories = [
  { name: '手机', icon: 'phone', hint: '拍照、续航、预算', scenario: scenarios[0] },
  { name: '耳机', icon: 'headphone', hint: '降噪、佩戴、音质', scenario: scenarios[1] },
  { name: '笔记本', icon: 'laptop', hint: '办公、轻薄、续航', scenario: scenarios[2] },
  { name: '相机', icon: 'camera', hint: '旅行、入门、画质', scenario: scenarios[3] },
  { name: '平板', icon: 'tablet', hint: '追剧、学习、预算', scenario: scenarios[4] },
  { name: '键盘', icon: 'keyboard', hint: '办公、游戏、手感', scenario: scenarios[5] },
];

export function Discover({ draft, onChange, onSubmit, onScenario, disabled, busy, expired, onReset }: {
  draft: string; onChange: (value: string) => void; onSubmit: (message: string) => void;
  onScenario: (message: string) => void;
  disabled: boolean; busy: boolean; expired: boolean; onReset: () => void;
}) {
  const canSubmit = !disabled && !busy && !expired && !!draft.trim();
  return <div className="discover-page">
    <div className="discover">
      <section className="hero">
        <div className="eyebrow-pill"><span className="spark" aria-hidden="true">✦</span>购物选择 · 不再为难</div>
        <h1>选好物，<em>不纠结。</em></h1>
        <p className="hero-sub">说说你的选购需求和预算<br />帮你比价查口碑，梳理选项，轻松敲定合适的商品。</p>
        <form className="hero-search" onSubmit={event => { event.preventDefault(); onSubmit(draft); }}>
          <label className="sr-only" htmlFor="discover-message">描述你的购物需求</label>
          <input id="discover-message" value={draft} maxLength={4000} disabled={disabled}
            onChange={event => onChange(event.target.value)}
            placeholder="输入你想买的东西，例如：3000 元以内的拍照手机" />
          <button className="hero-search-button" type="submit" disabled={!canSubmit}>{busy ? '正在查……' : '开始决策'}</button>
        </form>
        {expired && <p className="hero-hint">上一次对话已过期。<button className="text-button" disabled={busy} onClick={onReset}>开始新的对话</button></p>}
        <div className="hero-chips">
          {scenarios.slice(0, 3).map(scenario => <button className="hero-chip" key={scenario.id} disabled={disabled}
            onClick={() => onScenario(scenario.message)}>{scenario.label}</button>)}
        </div>
        <div className="category-section">
          <div className="category-grid">
            {categories.map(category => <button className="category-card" key={category.name} disabled={disabled}
              onClick={() => onScenario(category.scenario.message)}>
              <span className="category-icon"><Icon name={category.icon} /></span>
              <span className="category-info">
                <strong>{category.name}</strong>
                <small>{category.hint}</small>
              </span>
            </button>)}
          </div>
        </div>
      </section>
    </div>
  </div>;
}
