import { useEffect, useState } from 'react';
import type { Mode, Monitor, PriceHistory as History } from '../types';
import { api, errorMessage } from '../lib/api';
import { money } from '../lib/normalize';
import { Icon } from './Icon';
import { Modal } from './Modal';

export function formatDate(value?: string): string {
  if (!value) return '暂无记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai',
  }).format(date);
}
const statuses: Record<string, string> = { active: '观察中', triggered: '已达到目标', cancelled: '已取消' };
export function PriceHistory({ monitor }: { monitor: Monitor }) {
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState('');
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setHistory(null); setError('');
    api.history(monitor.skuId, controller.signal, monitor).then(setHistory).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error));
    });
    return () => controller.abort();
  }, [monitor.skuId, monitor.currency, monitor.platform, monitor.marketplaceId, monitor.priceScope, version]);
  return <div className="history-detail"><p className="modal-copy">{monitor.title}</p>
    {error ? <div className="error-state" role="alert"><p>{error}</p><button className="secondary" onClick={() => setVersion(value => value + 1)}>重试</button></div>
      : !history ? <p className="loading-text" role="status">正在读取历史记录……</p>
      : !history.points.length ? <div className="empty-inline"><Icon name="book" /><h3>还没有价格记录</h3><p>实际观察并保存价格后，这里会显示记录。</p></div>
      : <><p className="result-note">过去 180 天实际采集的记录，不代表平台官方历史最低价。{!['sufficient', 'strong'].includes(history.quality) ? '当前数据覆盖有限。' : ''}</p>
        <div className="table-wrap"><table><thead><tr><th>观察日期</th><th>价格</th><th>来源</th></tr></thead><tbody>{history.points.map(point => <tr key={point.date}>
          <td>{point.date}</td><td>{money(point.priceCents, history.currency)}</td><td>{point.sources.join('、') || '未返回'}</td>
        </tr>)}</tbody></table></div></>}
  </div>;
}
export function Monitors({ mode, mock, notify, onStart }: { mode: Mode; mock: boolean; notify: (message: string) => void; onStart: () => void }) {
  const [items, setItems] = useState<Monitor[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState('all');
  const [version, setVersion] = useState(0);
  const [cancel, setCancel] = useState<Monitor | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [history, setHistory] = useState<Monitor | null>(null);
  const [notifications, setNotifications] = useState<Awaited<ReturnType<typeof api.notifications>>>([]);
  const [notificationError, setNotificationError] = useState('');
  useEffect(() => {
    if (mode === 'demo') { setNotifications([]); return; }
    const controller = new AbortController();
    const load = () => api.notifications(controller.signal).then(items => { setNotifications(items); setNotificationError(''); })
      .catch(error => { if (!controller.signal.aborted) setNotificationError(errorMessage(error)); });
    void load();
    const timer = setInterval(() => void load(), 30000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [mode]);
  async function acknowledge(id: string) {
    try { await api.acknowledgeNotification(id); setNotifications(items => items.filter(item => item.id !== id)); }
    catch (error) { notify(errorMessage(error)); }
  }
  useEffect(() => {
    if (mode === 'demo') return;
    const controller = new AbortController();
    setLoading(true); setError('');
    api.monitors(controller.signal).then(setItems).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error));
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [mode, version]);
  async function confirmCancel() {
    if (!cancel || cancelling) return;
    setCancelling(true);
    try { await api.cancelMonitor(cancel.id); setItems(items => items.map(item => item.id === cancel.id ? { ...item, status: 'cancelled' } : item)); setCancel(null); notify('观察任务已取消。'); }
    catch (error) { notify(errorMessage(error)); }
    finally { setCancelling(false); }
  }
  const filtered = items.filter(item => filter === 'all' || item.status === filter);
  return <div className="page-content"><div className="page-heading"><div><div className="eyebrow">KEEP AN EYE ON IT</div><h1>价格观察</h1><p>把值得等待的选择，留在这里。</p></div>
    {mode === 'api' && <button className="secondary" disabled={loading || cancelling} onClick={() => setVersion(value => value + 1)}><Icon name="refresh" />刷新</button>}</div>
    <p className="info-note"><Icon name="info" />展示当前身份的观察任务。启用后端持续检查后，达到目标价的结果会保存在这里。</p>
    {mode === 'api' && notificationError && <p className="warning-text" role="status">通知暂时无法读取：{notificationError}</p>}
    {mode === 'api' && !!notifications.length && <section aria-label="降价通知" className="monitor-list">{notifications.map(item => <article className="monitor-row" key={item.id}>
      <div className="monitor-main"><span className="badge">已达到目标价</span><h3>{item.title}</h3><p>观察到 {money(item.currentPriceCents, item.currency)}，目标价 {money(item.targetPriceCents, item.currency)}</p></div>
      <button className="secondary" onClick={() => void acknowledge(item.id)}>标为已读</button></article>)}</section>}
    {mode === 'demo' ? <div className="empty-inline"><Icon name="bell" /><h2>还没有观察任务</h2><p>界面演示不创建真实观察任务。切换到服务模式后，可以通过对话明确提出目标价。</p><button className="primary" onClick={onStart}>回到决策工作台</button></div>
      : error ? <div className="error-state" role="alert"><p>{error}</p><button className="secondary" onClick={() => setVersion(value => value + 1)}>重新读取</button></div>
      : loading ? <div className="loading-text" role="status">正在读取观察任务……</div>
      : !items.length ? <div className="empty-inline"><Icon name="bell" /><h2>好价格，值得留意</h2><p>在对话中明确告诉 EviPick 要观察的商品和目标价，创建成功后会显示在这里。</p><button className="primary" onClick={onStart}>开始购物决策</button></div>
      : <><div className="list-toolbar"><span>{mock ? 'Mock 服务 · 示例任务' : `${items.length} 个观察任务`}</span><label className="filter-label">状态<select value={filter} onChange={event => setFilter(event.target.value)}><option value="all">全部</option><option value="active">观察中</option><option value="triggered">已达到目标</option><option value="cancelled">已取消</option></select></label></div>
        {!filtered.length && <p className="empty-inline">当前筛选下没有任务。</p>}
        <div className="monitor-list">{filtered.map(item => <article className="monitor-row" key={item.id}><div className="monitor-main"><span className={`badge ${item.status === 'cancelled' ? 'neutral' : ''}`}>{statuses[item.status] || '状态未知'}</span><h3>{item.title}</h3><p>最近检查：{formatDate(item.lastCheckedAt)}</p>{item.lastError && <p className="warning-text">最近检查未完成，请查看后端服务状态。</p>}</div><div className="monitor-prices"><div><span>观察到的价格</span><strong>{money(item.currentPriceCents, item.currency)}</strong></div><div><span>目标价</span><strong>{money(item.targetPriceCents, item.currency)}</strong></div></div><div className="monitor-actions"><button className="secondary" disabled={!item.skuId} onClick={() => setHistory(item)}>价格记录</button>{item.status !== 'cancelled' && <button className="text-button danger" disabled={cancelling} onClick={() => setCancel(item)}>取消观察</button>}</div></article>)}</div></>}
    {cancel && <Modal title="取消这项观察？" onClose={() => { if (!cancelling) setCancel(null); }}><p className="modal-copy">{cancel.title}</p><p className="modal-copy">取消后保留任务记录，不再继续观察。</p><div className="button-row"><button className="danger-button" disabled={cancelling} onClick={() => void confirmCancel()}>{cancelling ? '正在取消……' : '确认取消'}</button><button className="secondary" disabled={cancelling} onClick={() => setCancel(null)}>继续观察</button></div></Modal>}
    {history && <Modal title="实际观察到的价格" wide onClose={() => setHistory(null)}><PriceHistory monitor={history} /></Modal>}
  </div>;
}
