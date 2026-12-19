import { useCallback, useEffect, useRef, useState } from 'react';
import type { Candidate, Conversation, Mode, Readiness, ResearchModel, View } from './types';
import { api, errorMessage } from './lib/api';
import { money, priceLabel, safeUrl, shippingText, sourceLabel } from './lib/normalize';
import { preferences, savePreferences } from './lib/storage';
import { useConversations } from './hooks/useConversations';
import { Icon } from './components/Icon';
import { Modal } from './components/Modal';
import { Memories } from './components/Memories';
import { Discover } from './components/Discover';
import { Composer } from './components/Composer';
import { AnswerText } from './components/AnswerText';
import { ConsentCard } from './components/ConsentCard';
import { Candidates } from './components/Candidates';
import { QuickReplies } from './components/QuickReplies';
import { History } from './components/History';
import { Monitors, formatDate } from './components/Monitors';

function AssistantHeading({ personaId, name }: { personaId?: string; name?: string }) {
  const [failed, setFailed] = useState(false);
  const avatar = personaId ? `/avatars/${personaId}.jpg` : '';
  return <div className="assistant-heading">
    {avatar && !failed
      ? <img className="assistant-avatar" src={avatar} alt="" loading="lazy" onError={() => setFailed(true)} />
      : <span className="brand-dot" />}
    {name || 'EviPick'}
  </div>;
}

function CandidateDetail({ candidate, mock, fallbackSource }: {
  candidate: Candidate; mock: boolean; fallbackSource?: string;
}) {
  const source = candidate.source || fallbackSource;
  const labeled = { ...candidate, source };
  const shipping = shippingText(candidate);
  const original = candidate.originalPriceCents !== undefined && candidate.priceCents !== undefined &&
    candidate.originalPriceCents > candidate.priceCents ? candidate.originalPriceCents : undefined;
  const url = safeUrl(candidate.url);
  return <>
    {candidate.imageUrl && <div className="candidate-detail-media"><img src={candidate.imageUrl} alt={candidate.title} /></div>}
    <p className="modal-copy candidate-title">{candidate.title}</p>
    <dl className="evidence-list">
      {source && <div><dt>来源</dt><dd>{sourceLabel(source)}</dd></div>}
      {candidate.priceCents !== undefined && <div><dt>{priceLabel(labeled)}</dt><dd>{money(candidate.priceCents, candidate.currency)}</dd></div>}
      {original !== undefined && <div><dt>原价</dt><dd>{money(original, candidate.currency)}</dd></div>}
      {shipping && <div><dt>运费</dt><dd>{shipping.replace(/^运费：/, '')}</dd></div>}
      {candidate.shopName && <div><dt>卖家</dt><dd>{candidate.shopName}</dd></div>}
      {candidate.condition && <div><dt>成色</dt><dd>{candidate.condition}</dd></div>}
      {candidate.observedAt && <div><dt>采集时间</dt><dd>{formatDate(candidate.observedAt)}</dd></div>}
      {!!candidate.features?.length && <div><dt>商品标签</dt><dd>{candidate.features.join('、')}</dd></div>}
      <div><dt>商品标识</dt><dd>{candidate.id}</dd></div>
    </dl>
    {!mock && url ? <a className="primary button-link" href={url} target="_blank" rel="noopener noreferrer">打开原始商品页面<Icon name="external" /></a> : <p className="empty-link">{mock ? '演示内容不跳转商品页面。' : '暂无可用原始商品链接。'}</p>}
  </>;
}

type Dialog = { kind: 'settings' } | { kind: 'candidate'; candidate: Candidate; mock: boolean } |
  { kind: 'model'; model: ResearchModel; mock: boolean } | { kind: 'compare'; candidates: Candidate[] } |
  { kind: 'rename' | 'delete'; conversation: Conversation };

const navLabels: Record<View, string> = { discover: '发现', chat: '决策工作台', history: '历史记录', monitors: '价格观察' };
const navIcons: Record<View, string> = { discover: 'search', chat: 'chat', history: 'book', monitors: 'bell' };

export default function App() {
  const [initial] = useState(preferences);
  const [mode, setMode] = useState<Mode>(initial.mode);
  const [theme, setTheme] = useState(initial.theme);
  const [view, setView] = useState<View>('discover');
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
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setDialog(null); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, []);
  function navigate(next: View) { setView(next); }
  function newConversation() { if (store.busy) { notify('请先等待当前操作结束，或停止等待。'); return; } store.newConversation(); setDraft(''); navigate('discover'); }
  function send(message: string) {
    if (!canSend) { notify('服务尚未连接，可重试连接或选择界面演示。'); return false; }
    if (store.busy || store.active?.expired || uncertain) return false;
    if (mode === 'api' && store.active?.dataSource && readiness?.dataSource && store.active.dataSource !== readiness.dataSource) {
      notify('服务的商品源已变化，请开启新的决策。'); return false;
    }
    void store.send(message); navigate('chat'); return true;
  }
  function submitFromDiscover(message: string) {
    const text = message.trim();
    if (!text) return;
    if (send(text)) setDraft('');
  }
  function chooseScenario(message: string) {
    setDraft(message);
    document.getElementById('discover-message')?.focus();
  }
  function openConversation(id: string) { store.open(id); setDraft(''); navigate('chat'); }
  function changeMode(value: Mode) {
    if (store.busy) return;
    setMode(value); setDraft(''); setView('discover'); mountedRestore.current = false;
  }
  async function copy(text: string) { try { await navigator.clipboard.writeText(text); notify('回答已复制。'); } catch { notify('浏览器未允许复制，可选中文本手动复制。'); } }
  function openRename(conversation: Conversation) { setRenameValue(conversation.title); setDialog({ kind: 'rename', conversation }); }

  return <div className="app">
    <header className="topbar">
      <div className="topbar-inner">
        <a className="brand" href="#" onClick={event => { event.preventDefault(); navigate('discover'); }}><span className="brand-mark" aria-hidden="true" />EviPick<small>ALPHA</small></a>
        <nav className="top-nav" aria-label="主导航">
          {(['discover', 'chat', 'history', 'monitors'] as View[]).map(key => <button className={view === key ? 'active' : ''} key={key} aria-current={view === key ? 'page' : undefined} onClick={() => navigate(key)}>
            <Icon name={navIcons[key]} />{navLabels[key]}{key === 'history' && !!store.list.length && <small>{store.list.length}</small>}
          </button>)}
        </nav>
        <div className="top-actions">
          <button className="new-button" disabled={store.busy} onClick={newConversation}><Icon name="plus" />新决策</button>
          <button className={`connection-badge ${mode === 'demo' || readiness?.dataSource === 'mock_ebay' ? 'demo' : ''}`} onClick={() => setDialog({ kind: 'settings' })}><span className={`status-dot ${connection === 'online' || mode === 'demo' ? 'online' : ''}`} />{mode === 'demo' ? '界面演示' : readiness?.dataSource === 'mock_ebay' ? 'Mock 服务' : connection === 'connecting' ? '连接中' : connection === 'online' ? '服务已连接' : '服务未连接'}</button>
          <button className="icon-button" onClick={() => setTheme(value => value === 'light' ? 'dark' : 'light')} aria-label="切换深浅主题" aria-pressed={theme === 'dark'}><Icon name="theme" /></button>
          <button className="icon-button" onClick={() => setDialog({ kind: 'settings' })} aria-label="工作台设置"><Icon name="settings" /></button>
        </div>
      </div>
    </header>
    {mode === 'api' && connection === 'offline' && <div className="connection-banner" role="status"><Icon name="info" /><span>{connectionError || '当前服务尚未就绪。'} </span><button className="text-button" disabled={store.busy} onClick={() => void connect()}>重新连接</button><button className="text-button" disabled={store.busy} onClick={() => changeMode('demo')}>体验界面演示</button></div>}
    {mode === 'demo' && <div className="demo-banner"><span>界面演示中，内容为占位示例，不访问真实商品源。</span><button className="text-button" disabled={store.busy} onClick={() => changeMode('api')}>连接服务<Icon name="arrow" /></button></div>}
    <main className="main">
      {view === 'discover' ? <Discover draft={draft} onChange={setDraft} onSubmit={submitFromDiscover} onScenario={chooseScenario}
        disabled={!canSend || !!uncertain} busy={store.busy}
        expired={!!store.active?.expired} onReset={newConversation} />
        : view === 'chat' ? <div className="workspace"><section className="content" aria-label="购物决策">
          {!store.active ? <div className="empty-chat"><div className="empty-card">
            <span className="feature-tag">决策工作台</span>
            <h2>想买点什么？</h2>
            <p>说说需求和预算，我帮你挑。</p>
            <button className="primary" onClick={() => navigate('discover')}>去挑东西<Icon name="arrow" /></button>
          </div></div> : <>
            <div className="conversation" ref={feed}>
              <div className="conversation-heading"><div><h1>{store.active.title}</h1><p>{formatDate(store.active.createdAt)}</p></div><button className="icon-button" disabled={store.busy} aria-label="重命名" onClick={() => openRename(store.active!)}><Icon name="edit" /></button></div>
              {store.active.expired && <div className="error-state" role="alert"><p>会话已过期，本机记录仍可查看。</p><button className="primary" disabled={store.busy} onClick={newConversation}>开始新的决策</button></div>}
              {store.active.turns.map((turn, index) => <article className="turn" key={turn.id}><div className="user-message">{turn.user}</div><div className="assistant-message"><AssistantHeading personaId={turn.reply?.personaId} name={turn.reply?.personaName} />
                {turn.status === 'pending' ? <div className="waiting" role="status"><span className="spinner" />{({ queued: '研究已排队……', understanding: '正在理解需求……', planning: '正在制定研究计划……', researching: '正在查询商品与来源……', writing: '正在整理研究结果……', verifying: '正在核验回答……' } as Record<string, string>)[turn.stage || ''] || '正在提交研究……'}<small>停止等待后，可恢复会话继续查看结果。</small></div>
                  : turn.answer ? <>{turn.reply?.quickReplies ? <QuickReplies data={turn.reply.quickReplies} onSend={send} disabled={store.busy || !canSend || !!uncertain || index !== store.active!.turns.length - 1} /> : <AnswerText text={turn.answer} mock={mock} />}{turn.reply && <Candidates reply={turn.reply} mock={mock}
                    onEvidence={candidate => setDialog({ kind: 'candidate', candidate, mock })} onModel={model => setDialog({ kind: 'model', model, mock })}
                    onCompare={candidates => setDialog({ kind: 'compare', candidates })} onFollowup={send} disabled={store.busy || !canSend || !!uncertain || index !== store.active!.turns.length - 1} />}
                    {!turn.reply?.quickReplies && <div className="answer-actions"><button className="text-button" onClick={() => void copy(turn.answer!)}><Icon name="copy" />复制回答</button>
                      {!!turn.reply?.errors.length && <span className="warning-text">部分来源未取得结果</span>}</div>}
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
            </div>
            <Composer value={draft} onChange={setDraft} onSend={send} busy={store.busy} onStop={store.stop} source={source}
              disabled={!!store.active.expired || !!uncertain || (store.busy && !busyHere)} demo={mode === 'demo'} />
          </>}
        </section></div>
        : view === 'history' ? <History items={store.list} onOpen={openConversation} onRename={openRename} onDelete={conversation => setDialog({ kind: 'delete', conversation })} busy={store.busy} onStart={newConversation} />
        : <Monitors mode={mode} mock={readiness?.dataSource === 'mock_ebay'} notify={notify} onStart={newConversation} />}
    </main>
    {dialog && <Modal title={dialog.kind === 'settings' ? '工作台设置' : dialog.kind === 'candidate' ? '来源与商品详情' : dialog.kind === 'model' ? '公开问答引用' : dialog.kind === 'compare' ? '并排查看候选' : dialog.kind === 'rename' ? '给这次对话起个名字' : '删除这条记录？'} wide={dialog.kind === 'compare'} onClose={() => { if (store.pending?.kind !== 'delete') setDialog(null); }}>
      {dialog.kind === 'settings' && <><p className="modal-copy">选择连接现有 EviPick 服务，或体验不访问外部平台的界面演示。</p><div className="setting-row"><label htmlFor="work-mode">工作模式</label><select id="work-mode" value={mode} disabled={store.busy} onChange={event => changeMode(event.target.value as Mode)}><option value="api">连接 EviPick 服务</option><option value="demo">界面演示 · 不访问后端</option></select></div><div className="setting-row"><span>主题</span><button className="secondary" onClick={() => setTheme(value => value === 'light' ? 'dark' : 'light')}>{theme === 'light' ? '切换深色' : '切换浅色'}</button></div>
        <div className="settings-details"><div><span>服务状态</span><strong>{mode === 'demo' ? '界面演示，无外部调用' : connection === 'online' ? '已连接' : connection === 'connecting' ? '连接中' : '待连接'}</strong></div><div><span>商品来源</span><strong>{source}</strong></div><div><span>会话记录</span><strong>索引保存在当前浏览器</strong></div><div><span>账号登录</span><strong>由服务端令牌或网关识别</strong></div></div>{mode === 'api' && <Memories />}<p className="result-note">当前工作台面向本机 Alpha 使用。密钥配置保留在服务端，不写入浏览器。</p><div className="button-row">{mode === 'api' && <button className="primary" disabled={connection === 'connecting' || store.busy} onClick={() => void connect()}>重新连接服务</button>}<button className="secondary" onClick={() => setDialog(null)}>完成</button></div></>}
      {dialog.kind === 'candidate' && <CandidateDetail candidate={dialog.candidate} mock={dialog.mock} fallbackSource={lastReply?.platform || store.active?.dataSource} />}
      {dialog.kind === 'model' && <><p className="modal-copy candidate-title">{dialog.model.model}</p><p className="result-note">公开问答是内容样本，不代表销量、排名或商品质量结论。</p>{!dialog.mock && dialog.model.urls.length ? <div className="source-links">{dialog.model.urls.map((url, index) => <a href={url} target="_blank" rel="noopener noreferrer" key={url}>引用 {index + 1}<span>{new URL(url).hostname}</span><Icon name="external" /></a>)}</div> : <p className="empty-link">{dialog.mock ? '演示内容不含真实引用。' : '当前候选未返回可访问的原回答引用。'}</p>}</>}
      {dialog.kind === 'compare' && <><p className="modal-copy">按相同维度查看接口返回的数据。缺失字段保留空缺，具体取舍可继续向 EviPick 提问。</p><div className="table-wrap"><table><thead><tr><th>比较维度</th>{dialog.candidates.map(candidate => <th key={candidate.id}>{candidate.title}</th>)}</tr></thead><tbody><tr><th>价格</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{money(candidate.priceCents, candidate.currency)}</td>)}</tr><tr><th>运费</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{shippingText(candidate)}</td>)}</tr><tr><th>卖家</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.shopName || "未返回"}</td>)}</tr><tr><th>商品成色</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.condition || '未返回'}</td>)}</tr><tr><th>采集时间</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{candidate.observedAt || '未返回'}</td>)}</tr><tr><th>来源</th>{dialog.candidates.map(candidate => <td key={candidate.id}>{sourceLabel(candidate.source || lastReply?.platform)}</td>)}</tr></tbody></table></div></>}
      {dialog.kind === 'rename' && <form onSubmit={event => { event.preventDefault(); if (renameValue.trim()) { store.rename(dialog.conversation.id, renameValue); setDialog(null); notify('标题已保存在当前浏览器。'); } }}><p className="modal-copy">方便以后在历史记录里找到它。标题只保存在本机。</p><label className="field-label" htmlFor="research-title">标题</label><input className="text-input" id="research-title" value={renameValue} maxLength={60} onChange={event => setRenameValue(event.target.value)} autoFocus /><div className="button-row modal-actions"><button className="primary" type="submit" disabled={!renameValue.trim()}>保存标题</button><button className="secondary" type="button" onClick={() => setDialog(null)}>取消</button></div></form>}
      {dialog.kind === 'delete' && <><p className="modal-copy">将删除「{dialog.conversation.title}」的本机记录及对应服务端会话。此操作无法恢复。</p><div className="button-row"><button className="danger-button" disabled={store.busy} onClick={async () => { await store.remove(dialog.conversation.id); setDialog(null); }}>{store.busy ? '正在删除……' : '确认删除'}</button><button className="secondary" disabled={store.busy} onClick={() => setDialog(null)}>保留研究</button></div></>}
    </Modal>}
    {toast && <div className="toast" role="status" aria-live="polite"><span>{toast}</span><button onClick={() => setToast('')} aria-label="关闭提示"><Icon name="close" /></button></div>}
  </div>;
}
