import { useCallback, useEffect, useRef, useState } from 'react';
import type { Candidate, Conversation, Mode, Readiness, ResearchModel, View } from './types';
import { api, errorMessage } from './lib/api';
import { money, priceLabel, safeUrl, shippingText, sourceLabel } from './lib/normalize';
import { preferences, savePreferences } from './lib/storage';
import { useConversations } from './hooks/useConversations';
import { Icon } from './components/Icon';
import { Modal } from './components/Modal';
import { Memories } from './components/Memories';
import { Welcome } from './components/Welcome';
import { Composer } from './components/Composer';
import { AnswerText } from './components/AnswerText';
import { ConsentCard } from './components/ConsentCard';
import { Candidates } from './components/Candidates';
import { ResearchPanel } from './components/ResearchPanel';
import { History } from './components/History';
import { Monitors, formatDate } from './components/Monitors';

type Dialog = { kind: 'settings' } | { kind: 'candidate'; candidate: Candidate; mock: boolean } |
  { kind: 'model'; model: ResearchModel; mock: boolean } | { kind: 'compare'; candidates: Candidate[] } |
  { kind: 'rename' | 'delete'; conversation: Conversation };

export default function App() {
  const [initial] = useState(preferences);
  const [mode, setMode] = useState<Mode>(initial.mode);
  const [theme, setTheme] = useState(initial.theme);
  const [view, setView] = useState<View>('chat');
  const [mobileOpen, setMobileOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [toast, setToast] = useState('');
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const notify = useCallback((text: string) => { setToast(text); if (toastTimer.current) clearTimeout(toastTimer.current); toastTimer.current = setTimeout(() => setToast(''), 6500); }, []);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [connection, setConnection] = useState<'connecting' | 'online' | 'offline'>('connecting');
  const [connectionError, setConnectionError] = useState('');
  const connectionRequest = useRef<AbortController | null>(null);
  const store = useConversations(mode, mode === 'demo' ? 'demo' : readiness?.dataSource, notify, readiness?.userId);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const feed = useRef<HTMLDivElement>(null);
  const mountedRestore = useRef(false);
  const lastTurn = store.active?.turns.at(-1);
  const lastReply = [...(store.active?.turns || [])].reverse().find(turn => turn.reply)?.reply;
  const mock = mode === 'demo' || store.active?.dataSource === 'mock_ebay' || (!store.active && readiness?.dataSource === 'mock_ebay');
  const source = sourceLabel(mode === 'demo' ? 'demo' : readiness?.dataSource);
  const navLabels: Record<View, string> = { chat: '决策工作台', history: '我的研究', monitors: '价格观察' };
  const canSend = mode === 'demo' || connection === 'online';
  const busyHere = store.pending?.id === store.active?.id;
  const uncertain = store.active?.turns.some(turn => turn.status === 'interrupted');

  const connect = useCallback(async () => {
    connectionRequest.current?.abort();
    const controller = new AbortController(); connectionRequest.current = controller;
    setConnection('connecting'); setConnectionError('');
    try {
      const ready = await api.readiness(controller.signal);
      if (!controller.signal.aborted) { setReadiness(ready); setConnection(ready.status === 'ready' ? 'online' : 'offline'); }
    } catch (error) { if (!controller.signal.aborted) { setConnection('offline'); setReadiness(null); setConnectionError(errorMessage(error)); } }
  }, []);
  useEffect(() => { if (mode === 'api') void connect(); return () => connectionRequest.current?.abort(); }, [mode, connect]);
  useEffect(() => { document.documentElement.dataset.theme = theme; savePreferences(mode, theme); }, [mode, theme]);
  useEffect(() => () => { if (toastTimer.current) clearTimeout(toastTimer.current); }, []);
  useEffect(() => {
    if (!mountedRestore.current && connection === 'online' && mode === 'api') {
      mountedRestore.current = true;
      if (store.active?.sessionId || store.active?.turns.some(turn => turn.requestId && turn.status === 'interrupted')) void store.restore(store.active!.id);
    }
  }, [connection, mode, store]);
  useEffect(() => {
    const element = feed.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [store.active?.id, store.active?.turns.length, lastTurn?.status]);
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setMobileOpen(false); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, []);
  function navigate(view: View) { setView(view); setMobileOpen(false); }
  function newConversation() { if (store.busy) { notify('请先等待当前操作结束，或停止等待。'); return; } store.newConversation(); setDraft(''); navigate('chat'); }
  function send(message: string) {
    if (!canSend) { notify('服务尚未连接，可重试连接或选择界面演示。'); return false; }
    if (store.busy || store.active?.expired || uncertain) return false;
    if (mode === 'api' && store.active?.dataSource && readiness?.dataSource && store.active.dataSource !== readiness.dataSource) {
      notify('服务的商品源已变化，请开启新的决策。'); return false;
    }
    void store.send(message); navigate('chat'); return true;
  }
  function chooseScenario(message: string) { setDraft(message); document.getElementById('message')?.focus(); }
  function changeMode(value: Mode) {
    if (store.busy) return;
    setMode(value); setDraft(''); setView('chat'); mountedRestore.current = false;
  }
  async function copy(text: string) { try { await navigator.clipboard.writeText(text); notify('回答已复制。'); } catch { notify('浏览器未允许复制，可选中文本手动复制。'); } }
  function openRename(conversation: Conversation) { setRenameValue(conversation.title); setDialog({ kind: 'rename', conversation }); }

  return <div className="app">
    {mobileOpen && <button className="nav-backdrop" aria-label="关闭导航" onClick={() => setMobileOpen(false)} />}
    <aside className={`sidebar ${mobileOpen ? 'open' : ''}`} aria-label="主导航">
      <a className="brand" href="#" onClick={event => { event.preventDefault(); newConversation(); }}><span className="brand-dot" />EviPick<small>ALPHA</small></a>
      <div><button className="new-button" disabled={store.busy} onClick={newConversation}><Icon name="plus" />开启新的决策</button>
        <nav className="nav">{(['chat', 'history', 'monitors'] as View[]).map((key, index) => <button className={view === key ? 'active' : ''} key={key} aria-current={view === key ? 'page' : undefined} onClick={() => navigate(key)}><Icon name={['chat', 'book', 'bell'][index]} />{navLabels[key]}{key === 'history' && !!store.list.length && <small>{store.list.length}</small>}</button>)}</nav>
      </div>
      <section className="recent-section"><div className="section-label">最近的决策<span>{mode === 'demo' ? '示例' : '本机'}</span></div>
        {!store.list.length && <p className="recent-empty">下一次好决定，<br />从一个需求开始。</p>}
        {store.list.slice(0, 6).map(item => <button className={`history-item ${store.active?.id === item.id && view === 'chat' ? 'current' : ''}`} key={item.id}
          onClick={() => { store.open(item.id); setDraft(''); navigate('chat'); }} title={item.title}><Icon name="chat" /><span>{item.title}</span></button>)}
      </section>
      <div className="sidebar-spacer" /><div className="side-note"><strong>每一个结论，都有出处。</strong>从使用体验到商品信息，<br />让购买决定有据可依。</div>
      <div className="profile"><div className="avatar">P</div><div><p>本机工作台</p><small>{mode === 'demo' ? '界面演示' : source}</small></div><button className="icon-button" onClick={() => setDialog({ kind: 'settings' })} aria-label="工作台设置"><Icon name="settings" /></button></div>
    </aside>
    <main className="main"><header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-toggle" onClick={() => setMobileOpen(value => !value)} aria-label="展开导航" aria-expanded={mobileOpen}><Icon name="menu" /></button><strong>EviPick 工作台</strong><span>/</span><span className="breadcrumb-title">{view === 'chat' ? store.active?.title || '新的购物决策' : navLabels[view]}</span></div>
      <div className="top-actions"><button className={`connection-badge ${mode === 'demo' || readiness?.dataSource === 'mock_ebay' ? 'demo' : ''}`} onClick={() => setDialog({ kind: 'settings' })}><span className={`status-dot ${connection === 'online' || mode === 'demo' ? 'online' : ''}`} />{mode === 'demo' ? '界面演示 · 示例' : readiness?.dataSource === 'mock_ebay' ? 'Mock 服务 · 示例' : connection === 'connecting' ? '连接中' : connection === 'online' ? '服务已连接' : '服务未连接'}</button><button className="icon-button" onClick={() => setTheme(value => value === 'light' ? 'dark' : 'light')} aria-label="切换深浅主题" aria-pressed={theme === 'dark'}><Icon name="theme" /></button></div>
    </header>
    {mode === 'api' && connection === 'offline' && <div className="connection-banner" role="status"><Icon name="info" /><span>{connectionError || '当前服务尚未就绪。'} </span><button className="text-button" disabled={store.busy} onClick={() => void connect()}>重新连接</button><button className="text-button" disabled={store.busy} onClick={() => changeMode('demo')}>体验界面演示</button></div>}
    {mode === 'demo' && <div className="demo-banner"><span>界面演示中，内容为占位示例，不访问真实商品源。</span><button className="text-button" disabled={store.busy} onClick={() => changeMode('api')}>连接服务<Icon name="arrow" /></button></div>}
    {view === 'chat' ? <div className="workspace"><section className="content" aria-label="购物决策">
      {!store.active ? <Welcome onSelect={chooseScenario} /> : <div className="conversation" ref={feed}>
        <div className="conversation-heading"><div><h1>{store.active.title}</h1><p>{formatDate(store.active.createdAt)} · {store.active.mode === 'demo' ? '界面示例' : sourceLabel(store.active.dataSource)}</p></div><button className="icon-button" disabled={store.busy} aria-label="重命名当前研究" onClick={() => openRename(store.active!)}><Icon name="edit" /></button></div>
        {store.active.expired && <div className="error-state" role="alert"><p>会话已过期，本机记录仍可查看。</p><button className="primary" disabled={store.busy} onClick={newConversation}>开始新的决策</button></div>}
        {store.active.turns.map((turn, index) => <article className="turn" key={turn.id}><div className="user-message">{turn.user}</div><div className="assistant-message"><div className="assistant-heading"><span className="brand-dot" />EviPick
          {turn.status === 'complete' && <span className={`verification-label ${turn.reply?.verified && !mock ? 'verified' : ''}`}>{mock ? '示例内容' : turn.reply?.verified === true ? '回答通过校验' : turn.reply?.verified === false ? '未通过校验' : '历史回答'}</span>}</div>
          {turn.status === 'pending' ? <div className="waiting" role="status"><span className="spinner" />{({ queued: '研究已排队……', understanding: '正在理解需求……', planning: '正在制定研究计划……', researching: '正在查询商品与来源……', writing: '正在整理研究结果……', verifying: '正在核验回答……' } as Record<string, string>)[turn.stage || ''] || '正在提交研究……'}<small>停止等待后，可恢复会话继续查看结果。</small></div>
            : turn.answer ? <><AnswerText text={turn.answer} mock={mock} />{turn.reply && <Candidates reply={turn.reply} mock={mock}
              onEvidence={candidate => setDialog({ kind: 'candidate', candidate, mock })} onModel={model => setDialog({ kind: 'model', model, mock })}
              onCompare={candidates => setDialog({ kind: 'compare', candidates })} onFollowup={send} disabled={store.busy || !canSend || !!uncertain || index !== store.active!.turns.length - 1} />}
              <div className="answer-actions"><button className="text-button" onClick={() => void copy(turn.answer!)}><Icon name="copy" />复制回答</button>
                {!!turn.reply?.errors.length && <span className="warning-text">部分来源未取得结果</span>}</div>
            </> : null}
          {(turn.status === 'error' || turn.status === 'interrupted') && <div className="error-state" role="alert"><p>{turn.error}</p><div className="button-row">
            {(store.active!.sessionId || turn.requestId) && <button className="secondary" disabled={store.busy || !canSend} onClick={() => void store.restore(store.active!.id)}>恢复会话</button>}
            {turn.status === 'error' && <button className="secondary" disabled={store.busy} onClick={() => { setDraft(turn.user); document.getElementById('message')?.focus(); }}>编辑后重试</button>}
            {turn.status === 'interrupted' && !(store.active!.sessionId || turn.requestId) && <button className="secondary" disabled={store.busy} onClick={newConversation}>开启新的决策</button>}</div></div>}
          {index === store.active!.turns.length - 1 && turn.status === 'complete' && !store.active!.expired && <ConsentCard phase={store.active!.phase} onSend={send} disabled={store.busy || !canSend} />}
        </div></article>)}
        {busyHere && store.pending?.kind === 'restore' && <p className="loading-text" role="status">正在恢复服务端会话……</p>}
        {!!lastReply?.features.length && <div className="brief">{lastReply.features.map(feature => <span className="chip" key={feature}>{feature}</span>)}</div>}
        {store.active.sessionId && <button className="text-button restore-button" disabled={store.busy || !canSend} onClick={() => void store.restore(store.active!.id)}><Icon name="refresh" />恢复会话</button>}
      </div>}
      <Composer value={draft} onChange={setDraft} onSend={send} busy={store.busy} onStop={store.stop} source={source}
        disabled={!!store.active?.expired || !!uncertain || (store.busy && !busyHere)} demo={mode === 'demo'} />
    </section><ResearchPanel reply={lastReply} phase={store.active?.phase || 'idle'} busy={busyHere && store.busy} source={source} mock={mock} /></div>
      : view === 'history' ? <History items={store.list} onOpen={id => { store.open(id); navigate('chat'); }} onRename={openRename} onDelete={conversation => setDialog({ kind: 'delete', conversation })} busy={store.busy} onStart={newConversation} />
      : <Monitors mode={mode} mock={readiness?.dataSource === 'mock_ebay'} notify={notify} onStart={newConversation} />}
    </main>
    {dialog && <Modal title={dialog.kind === 'settings' ? '工作台设置' : dialog.kind === 'candidate' ? '来源与商品详情' : dialog.kind === 'model' ? '公开问答引用' : dialog.kind === 'compare' ? '并排查看候选' : dialog.kind === 'rename' ? '给这次研究起个名字' : '删除这次研究？'} wide={dialog.kind === 'compare'} onClose={() => { if (store.pending?.kind !== 'delete') setDialog(null); }}>
      {dialog.kind === 'settings' && <><p className="modal-copy">选择连接现有 EviPick 服务，或体验不访问外部平台的界面演示。</p><div className="setting-row"><label htmlFor="work-mode">工作模式</label><select id="work-mode" value={mode} disabled={store.busy} onChange={event => changeMode(event.target.value as Mode)}><option value="api">连接 EviPick 服务</option><option value="demo">界面演示 · 示例内容</option></select></div><div className="setting-row"><span>主题</span><button className="secondary" onClick={() => setTheme(value => value === 'light' ? 'dark' : 'light')}>{theme === 'light' ? '切换深色' : '切换浅色'}</button></div>
        <div className="settings-details"><div><span>服务状态</span><strong>{mode === 'demo' ? '界面演示，无外部调用' : connection === 'online' ? '已连接' : connection === 'connecting' ? '连接中' : '待连接'}</strong></div><div><span>商品来源</span><strong>{source}</strong></div><div><span>会话记录</span><strong>索引保存在当前浏览器</strong></div><div><span>账号登录</span><strong>由服务端令牌或网关识别</strong></div></div>{mode === 'api' && <Memories />}<p className="result-note">当前工作台面向本机 Alpha 使用。密钥配置保留在服务端，不写入浏览器。</p><div className="button-row">{mode === 'api' && <button className="primary" disabled={connection === 'connecting' || store.busy} onClick={() => void connect()}>重新连接服务</button>}<button className="secondary" onClick={() => setDialog(null)}>完成</button></div></>}
      {dialog.kind === 'candidate' && <><p className="modal-copy candidate-title">{dialog.candidate.title}</p>{dialog.mock && <p className="info-note">示例数据，不代表真实在售商品。</p>}<dl className="evidence-list"><div><dt>来源</dt><dd>{sourceLabel(dialog.candidate.source || lastReply?.platform || store.active?.dataSource)}</dd></div><div><dt>{priceLabel(dialog.candidate)}</dt><dd>{money(dialog.candidate.priceCents, dialog.candidate.currency)}</dd></div><div><dt>原价</dt><dd>{money(dialog.candidate.originalPriceCents, dialog.candidate.currency)}</dd></div><div><dt>运费</dt><dd>{shippingText(dialog.candidate).replace(/^运费：/, "")}</dd></div><div><dt>卖家</dt><dd>{dialog.candidate.shopName || "接口未返回"}</dd></div><div><dt>成色</dt><dd>{dialog.candidate.condition || '接口未返回'}</dd></div><div><dt>采集时间</dt><dd>{dialog.candidate.observedAt || '接口未返回'}</dd></div><div><dt>商品标识</dt><dd>{dialog.candidate.id}</dd></div></dl><p className="result-note">刊登价不代表最终到手价，运费、税费和退货条件需在原始来源确认。</p>{!dialog.mock && safeUrl(dialog.candidate.url) ? <a className="primary button-link" href={dialog.candidate.url} target="_blank" rel="noopener noreferrer">打开原始商品页面<Icon name="external" /></a> : <p className="empty-link">{dialog.mock ? '演示内容不跳转商品页面。' : '接口未返回可用的原始商品链接。'}</p>}</>}
      {dialog.kind === 'model' && <><p className="modal-copy candidate-title">{dialog.model.model}</p><p className="result-note">公开问答是内容样本，不代表销量、排名或商品质量结论。</p>{!dialog.mock && dialog.model.urls.length ? <div className="source-links">{dialog.model.urls.map((url, index) => <a href={url} target="_blank" rel="noopener noreferrer" key={url}>引用 {index + 1}<span>{new URL(url).hostname}</span><Icon name="external" /></a>)}</div> : <p className="empty-link">{dialog.mock ? '示例内容没有真实引用。' : '当前候选未返回可访问的原回答引用。'}</p>}</>}
      {dialog.kind === 'compare' && <><p className="modal-copy">按相同维度查看接口返回的数据。缺失字段保留空缺，具体取舍可继续向 EviPick 提问。</p><div className="table-wrap"><table><thead><tr><th>比较维度</th>{dialog.candidates.map(candidate => <th key={candidate.id}>{candidate.title}</th>)}</tr></thead><tbody><tr><th>价格</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{money(candidate.priceCents, candidate.currency)}</td>)}</tr><tr><th>运费</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{shippingText(candidate)}</td>)}</tr><tr><th>卖家</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.shopName || "未返回"}</td>)}</tr><tr><th>商品成色</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.condition || '未返回'}</td>)}</tr><tr><th>采集时间</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.observedAt || '未返回'}</td>)}</tr><tr><th>来源</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{sourceLabel(candidate.source || lastReply?.platform)}</td>)}</tr></tbody></table></div></>}
      {dialog.kind === 'rename' && <form onSubmit={event => { event.preventDefault(); if (renameValue.trim()) { store.rename(dialog.conversation.id, renameValue); setDialog(null); notify('标题已保存在当前浏览器。'); } }}><p className="modal-copy">便于以后找到这次研究。标题修改仅保存在本机。</p><label className="field-label" htmlFor="research-title">研究标题</label><input className="text-input" id="research-title" value={renameValue} maxLength={60} onChange={event => setRenameValue(event.target.value)} autoFocus /><div className="button-row modal-actions"><button className="primary" type="submit" disabled={!renameValue.trim()}>保存标题</button><button className="secondary" type="button" onClick={() => setDialog(null)}>取消</button></div></form>}
      {dialog.kind === 'delete' && <><p className="modal-copy">将删除「{dialog.conversation.title}」的本机记录及对应服务端会话。此操作无法恢复。</p><div className="button-row"><button className="danger-button" disabled={store.busy} onClick={async () => { await store.remove(dialog.conversation.id); setDialog(null); }}>{store.busy ? '正在删除……' : '确认删除'}</button><button className="secondary" disabled={store.busy} onClick={() => setDialog(null)}>保留研究</button></div></>}
    </Modal>}
    {toast && <div className="toast" role="status" aria-live="polite"><span>{toast}</span><button onClick={() => setToast('')} aria-label="关闭提示"><Icon name="close" /></button></div>}
  </div>;
}
