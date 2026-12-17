import { useState } from 'react';
import type { Conversation } from '../types';
import { formatDate } from './Monitors';
import { Icon } from './Icon';

export function History({ items, onOpen, onRename, onDelete, busy, onStart }: {
  items: Conversation[]; onOpen: (id: string) => void; onRename: (item: Conversation) => void;
  onDelete: (item: Conversation) => void; busy: boolean; onStart: () => void;
}) {
  const [query, setQuery] = useState('');
  const filtered = items.filter(item => `${item.title} ${item.turns.map(turn => turn.user).join(' ')}`.toLowerCase().includes(query.toLowerCase()));
  return <div className="page-content"><div className="page-heading"><div><div className="eyebrow">PICK UP WHERE YOU LEFT OFF</div><h1>我的研究</h1><p>每一次研究，都可以继续。</p></div><button className="primary" disabled={busy} onClick={onStart}><Icon name="plus" />新的决策</button></div>
    <div className="search-field"><Icon name="search" /><label className="sr-only" htmlFor="history-search">搜索研究记录</label><input id="history-search" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索标题或购物需求" /></div>
    <p className="result-note">索引和重命名保存在当前浏览器。清除浏览器数据后，本机索引会丢失。</p>
    {!filtered.length ? <div className="empty-inline"><Icon name="book" /><h2>{query ? '没有找到匹配的研究' : '你的下一次好决定，从这里开始'}</h2><p>{query ? '试试其他关键词。' : '告诉 EviPick 你的购物需求，记录就会显示在这里。'}</p>{!query && <button className="primary" disabled={busy} onClick={onStart}>开始购物决策</button>}</div>
      : <div className="history-list">{filtered.map(item => <article className="history-row" key={item.id}><button className="history-open" onClick={() => onOpen(item.id)}><span className="history-icon"><Icon name="chat" /></span><div><h3>{item.title}</h3><p>{formatDate(item.updatedAt)} · {item.turns.filter(turn => turn.status === 'complete').length} 轮对话{item.expired ? ' · 会话已过期' : ''}{item.mode === 'demo' ? ' · 界面示例' : ''}</p></div><Icon name="arrow" /></button><div className="row-actions"><button className="icon-button" disabled={busy} aria-label={`重命名 ${item.title}`} onClick={() => onRename(item)}><Icon name="edit" /></button><button className="icon-button" disabled={busy} aria-label={`删除 ${item.title}`} onClick={() => onDelete(item)}><Icon name="trash" /></button></div></article>)}</div>}
  </div>;
}
