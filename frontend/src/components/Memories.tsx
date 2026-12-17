import { useState } from 'react';
import { api, errorMessage } from '../lib/api';

export function Memories() {
  const [items, setItems] = useState<{ id: string; content: string }[] | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<string | null>(null);
  async function load() {
    setBusy(true); setError('');
    try { setItems(await api.memories()); } catch (error) { setError(errorMessage(error)); }
    finally { setBusy(false); }
  }
  async function remove(id: string) {
    setBusy(true); setError('');
    try { await api.forgetMemory(id); setItems(items => items?.filter(item => item.id !== id) || []); setConfirm(null); }
    catch (error) { setError(errorMessage(error)); }
    finally { setBusy(false); }
  }
  return <section aria-label="长期记忆"><div className="setting-row"><span>长期购物偏好</span><button className="secondary" disabled={busy} onClick={() => void load()}>{busy ? '正在处理……' : '查看我的记忆'}</button></div>
    {error && <p className="warning-text" role="alert">{error}</p>}
    {items && !items.length && <p className="result-note">当前身份没有已保存的长期偏好。</p>}
    {items?.map(item => <div className="setting-row" key={item.id}><span>{item.content}</span><button className="text-button danger" disabled={busy}
      onClick={() => confirm === item.id ? void remove(item.id) : setConfirm(item.id)}>{confirm === item.id ? '确认删除这条记忆' : '删除'}</button>
      {confirm === item.id && <button className="text-button" disabled={busy} onClick={() => setConfirm(null)}>保留</button>}</div>)}
  </section>;
}
