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
  return <div className="page-content"><div className="page-heading"><div><h1>历史记录</h1><p>之前问过的问题和结果都在这里。</p></div><button className="primary" disabled={busy} onClick={onStart}><Icon name="plus" />新对话</button></div>
    <div className="search-field"><Icon name="search" /><label className="sr-only" htmlFor="history-search">搜索历史记录</label><input id="history-search" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索标题或内容" /></div>
    <p className="result-note">记录保存在当前浏览器，清除浏览器数据后会丢失。</p>
    {!filtered.length ? <div className="empty-inline"><Icon name="book" /><h2>{query ? '没有找到相关记录' : '还没有历史记录'}</h2><p>{query ? '换个关键词试试。' : '去发现页输入想买什么，问过的问题会出现在这里。'}</p>{!query && <button className="primary" disabled={busy} onClick={onStart}>去发现</button>}</div>
      : <div className="history-list">{filtered.map(item => <article className="history-row" key={item.id}><button className="history-open" onClick={() => onOpen(item.id)}><span className="history-icon"><Icon name="chat" /></span><div><h3>{item.title}</h3><p>{formatDate(item.updatedAt)} · {item.turns.filter(turn => turn.status === 'complete').length} 轮对话{item.expired ? ' · 已过期' : ''}</p></div><Icon name="arrow" /></button><div className="row-actions"><button className="icon-button" disabled={busy} aria-label={`重命名 ${item.title}`} onClick={() => onRename(item)}><Icon name="edit" /></button><button className="icon-button" disabled={busy} aria-label={`删除 ${item.title}`} onClick={() => onDelete(item)}><Icon name="trash" /></button></div></article>)}</div>}
  </div>;
}
