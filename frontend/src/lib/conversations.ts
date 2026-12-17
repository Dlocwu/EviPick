import type { Conversation, Reply, Snapshot, Turn } from '../types';

export function reconcile(old: Conversation, snapshot: Snapshot): Conversation {
  const completed: Turn[] = snapshot.turns.map((turn, index) => {
    const cached = old.turns.find(item => item.turnId === turn.turnId && item.user === turn.user && item.answer === turn.assistant);
    let reply: Reply | undefined = cached?.reply;
    if (index === snapshot.turns.length - 1) {
      reply = reply ? { ...reply, phase: snapshot.phase, proposedPlatform: snapshot.proposedPlatform,
        candidates: reply.candidates.length ? snapshot.candidates : [],
      } : {
        sessionId: snapshot.sessionId, turnId: turn.turnId, answer: turn.assistant, verified: null,
        phase: snapshot.phase, candidates: snapshot.candidates, models: snapshot.models,
        platform: snapshot.platform, proposedPlatform: snapshot.proposedPlatform,
        features: [], issues: [], errors: [], sources: [],
      };
    }
    return { id: cached?.id || crypto.randomUUID(), turnId: turn.turnId, user: turn.user,
      answer: turn.assistant, status: 'complete', createdAt: turn.createdAt, reply };
  });
  // The read API cannot cancel a running request. Keep ambiguous writes visible until their exact turn is returned.
  const unresolved = old.turns.filter(turn => turn.status !== 'complete' && !snapshot.turns.some(server =>
    server.turnId === turn.turnId && server.user === turn.user));
  return { ...old, phase: snapshot.phase, expired: false, turns: [...completed, ...unresolved], updatedAt: new Date().toISOString() };
}

// Legacy API records belong only to the local anonymous workbench.
export function belongsToUser(item: Conversation, mode: Conversation['mode'], userId?: string): boolean {
  return item.mode === mode && (mode === 'demo' || userId !== undefined && (item.userId || 'anonymous') === userId);
}
