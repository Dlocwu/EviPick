import { useEffect, useRef, useState } from 'react';
import type { Conversation, Mode, Turn } from '../types';
import { api, ApiError, errorMessage } from '../lib/api';
import { activeId, loadConversations, saveActive, saveConversations } from '../lib/storage';
import { demoReply, waitForDemo } from '../lib/demo';
import { belongsToUser, reconcile } from '../lib/conversations';
import { shortSearchTitle } from '../lib/normalize';

type Pending = { id: string; controller: AbortController; kind: 'send' | 'restore' | 'delete' };
export function useConversations(mode: Mode, dataSource: string | undefined, notify: (text: string) => void, userId?: string) {
  const [items, setItems] = useState(loadConversations);
  const ref = useRef(items);
  const [selectedId, setSelectedId] = useState<string | null>(() => activeId(mode));
  const [pending, setPending] = useState<Pending | null>(null);
  const pendingRef = useRef<Pending | null>(null);
  const notice = useRef(notify); notice.current = notify;
  const writeWarning = useRef(false);
  function commit(update: (items: Conversation[]) => Conversation[]) {
    const next = update(ref.current);
    ref.current = next; setItems(next);
    if (!saveConversations(next) && !writeWarning.current) { writeWarning.current = true; notice.current('浏览器无法保存记录，关闭页面后可能丢失本次对话。'); }
  }
  function update(id: string, change: (item: Conversation) => Conversation) {
    commit(items => items.map(item => item.id === id ? change(item) : item));
  }
  function select(id: string | null) { setSelectedId(id); saveActive(mode, id); }
  function startPending(id: string, kind: Pending['kind']) {
    const operation = { id, kind, controller: new AbortController() };
    pendingRef.current = operation; setPending(operation); return operation;
  }
  function finish(operation: Pending) { if (pendingRef.current === operation) { pendingRef.current = null; setPending(null); } }
  useEffect(() => { setSelectedId(activeId(mode)); }, [mode]);
  useEffect(() => () => pendingRef.current?.controller.abort(), []);
  const list = items.filter(item => belongsToUser(item, mode, userId));
  const active = list.find(item => item.id === selectedId);
  async function send(message: string) {
    if (pendingRef.current || !message.trim() || mode === 'api' && !userId) return;
    let conversation = ref.current.find(item => item.id === selectedId && belongsToUser(item, mode, userId));
    if (conversation?.expired) { notice.current('这个会话已过期，请开启新的决策。'); return; }
    if (mode === 'api' && conversation?.dataSource && dataSource && conversation.dataSource !== dataSource) {
      notice.current('服务的商品源已变化，请开启新的决策，避免混用原会话的来源。'); return;
    }
    if (conversation?.turns.some(turn => turn.status === 'interrupted')) {
      notice.current('请先恢复会话，确认上次请求是否已完成。'); return;
    }
    if (!conversation) {
      const now = new Date().toISOString();
      conversation = { id: crypto.randomUUID(), title: shortSearchTitle(message), mode, userId: mode === 'api' ? userId : undefined, dataSource, createdAt: now, updatedAt: now, turns: [], phase: 'idle' };
      commit(items => [conversation!, ...items].slice(0, 50)); select(conversation.id);
    }
    const id = conversation.id;
    const turn: Turn = { id: crypto.randomUUID(), turnId: (conversation.turns.filter(turn => turn.status === 'complete').at(-1)?.turnId || 0) + 1,
      user: message.trim(), requestId: crypto.randomUUID(), requestSessionId: conversation.sessionId, createdAt: new Date().toISOString(), status: 'pending' };
    const operation = startPending(id, 'send');
    update(id, item => ({ ...item, updatedAt: turn.createdAt, turns: [...item.turns, turn] }));
    let received = false;
    try {
      const reply = mode === 'demo'
        ? (await waitForDemo(operation.controller.signal), demoReply(message, conversation))
        : await api.waitJob(
            await api.submitChat(message.trim(), turn.requestSessionId, turn.requestId!, operation.controller.signal),
            operation.controller.signal, job => update(id, item => ({ ...item, sessionId: job.sessionId,
              turns: item.turns.map(item => item.id === turn.id ? { ...item, jobId: job.id, stage: job.stage } : item) })));
      received = true;
      update(id, item => ({ ...item, sessionId: mode === 'api' ? reply.sessionId : undefined, phase: reply.phase,
        turns: item.turns.map(item => item.id === turn.id ? { ...item, status: 'complete', answer: reply.answer, reply, turnId: reply.turnId } : item) }));
      if (mode === 'api') {
        try {
          const snapshot = await api.session(reply.sessionId, operation.controller.signal);
          update(id, item => ({ ...item, phase: snapshot.phase, turns: item.turns.map(item => item.id === turn.id && item.reply
            ? { ...item, reply: { ...item.reply, phase: snapshot.phase, proposedPlatform: snapshot.proposedPlatform } } : item) }));
        } catch { /* The complete POST reply remains available if the optional context refresh fails. */ }
      }
    } catch (error) {
      if (!received) {
        const uncertain = mode !== 'demo' && (operation.controller.signal.aborted || (error instanceof ApiError && (error.status >= 500 || ['TIMEOUT', 'NETWORK_ERROR', 'INVALID_RESPONSE', 'INTERNAL_ERROR', 'REQUEST_CONFLICT'].includes(error.code))));
        update(id, item => ({ ...item, expired: error instanceof ApiError && error.code === 'SESSION_NOT_FOUND' || item.expired,
          turns: item.turns.map(item => item.id === turn.id ? { ...item, status: uncertain ? 'interrupted' : 'error',
            error: mode === 'demo' && operation.controller.signal.aborted ? '演示已停止，可编辑后重新发送。' : errorMessage(error) } : item) }));
      }
    } finally { finish(operation); }
  }
  async function restore(id: string) {
    if (pendingRef.current) return;
    const item = ref.current.find(item => item.id === id);
    if (!item || item.mode !== 'api' || !belongsToUser(item, mode, userId)) return;
    const operation = startPending(id, 'restore');
    try {
      const interrupted = item.turns.find(turn => turn.status === 'interrupted' && turn.requestId);
      if (interrupted) {
        let job;
        try {
          job = interrupted.jobId ? await api.job(interrupted.jobId, operation.controller.signal)
            : await api.submitChat(interrupted.user, interrupted.requestSessionId, interrupted.requestId!, operation.controller.signal);
        } catch (error) {
          if (error instanceof ApiError && error.code === 'JOB_NOT_FOUND' && item.sessionId) {
            const snapshot = await api.session(item.sessionId, operation.controller.signal);
            update(id, old => reconcile(old, snapshot));
            notice.current('任务记录已不可用，已读取服务端保存的会话。');
            return;
          }
          throw error;
        }
        update(id, old => ({ ...old, sessionId: job.sessionId, turns: old.turns.map(turn => turn.id === interrupted.id ? { ...turn, jobId: job.id, stage: job.stage } : turn) }));
        try {
          const reply = await api.waitJob(job, operation.controller.signal, next => update(id, old => ({ ...old,
            turns: old.turns.map(turn => turn.id === interrupted.id ? { ...turn, stage: next.stage } : turn) })));
          update(id, old => ({ ...old, phase: reply.phase, turns: old.turns.map(turn => turn.id === interrupted.id
            ? { ...turn, status: 'complete', answer: reply.answer, reply, turnId: reply.turnId, error: undefined } : turn) }));
        } catch (error) {
          if (error instanceof ApiError && ['JOB_TIMEOUT', 'JOB_FAILED', 'JOB_INTERRUPTED'].includes(error.code)) {
            update(id, old => ({ ...old, turns: old.turns.map(turn => turn.id === interrupted.id ? { ...turn, status: 'error', error: errorMessage(error) } : turn) }));
          }
          if (!(error instanceof ApiError && ['JOB_TIMEOUT', 'JOB_FAILED', 'JOB_INTERRUPTED'].includes(error.code))) throw error;
          notice.current(errorMessage(error));
        }
      }
      const sessionId = ref.current.find(item => item.id === id)?.sessionId;
      if (!sessionId) return;
      const snapshot = await api.session(sessionId, operation.controller.signal);
      update(id, old => reconcile(old, snapshot));
      notice.current('已读取服务端会话。');
    } catch (error) {
      if (error instanceof ApiError && error.code === 'SESSION_NOT_FOUND') update(id, item => ({ ...item, expired: true }));
      notice.current(errorMessage(error));
    } finally { finish(operation); }
  }
  async function remove(id: string) {
    if (pendingRef.current) return;
    const conversation = ref.current.find(item => item.id === id);
    if (!conversation || !belongsToUser(conversation, mode, userId)) return;
    const operation = startPending(id, 'delete');
    try {
      if (conversation.sessionId && !conversation.expired) {
        try { await api.deleteSession(conversation.sessionId); }
        catch (error) { if (!(error instanceof ApiError && error.code === 'SESSION_NOT_FOUND')) throw error; }
      }
      commit(items => items.filter(item => item.id !== id));
      if (selectedId === id) select(null);
      notice.current('研究记录已删除。');
    } catch (error) { notice.current(errorMessage(error)); }
    finally { finish(operation); }
  }
  function rename(id: string, title: string) { if (title.trim()) update(id, item => ({ ...item, title: title.trim().slice(0, 60) })); }
  function newConversation() { if (pendingRef.current) { notice.current('请先等待当前操作结束，或停止等待。'); return; } select(null); }
  return { list, active, busy: pending !== null, pending, send, restore, remove, rename,
    open: (id: string) => { select(id); void restore(id); }, newConversation,
    stop: () => { if (pendingRef.current?.kind !== 'delete') pendingRef.current?.controller.abort(); } };
}
