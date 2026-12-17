import type { Conversation, Reply } from '../types';

export function demoReply(message: string, conversation: Conversation): Reply {
  const turnId = conversation.turns.filter(turn => turn.status === 'complete').length + 1;
  const consent = /同意|可以|允许|先不|不用/.test(message) && conversation.phase === 'awaiting_zhihu_consent';
  const followup = conversation.turns.some(turn => turn.reply?.candidates.length);
  const isSocial = /^(你好|谢谢|你能做什么)[！!。?？]*$/.test(message);
  const reply: Reply = { sessionId: conversation.id.replaceAll('-', '').slice(0, 32), turnId, verified: false,
    answer: '', phase: 'idle', candidates: [], models: [], features: [], issues: [], sources: [], errors: [], platform: 'demo' };
  if (isSocial) {
    reply.answer = '你好，我是 EviPick。说说你想买什么，以及你的使用场景，我们一起把选择理清楚。\n\n当前是**界面演示模式**，不会查询真实商品或价格。';
  } else if (consent || followup) {
    reply.answer = '下面展示候选卡片的布局。接入真实服务后，每个候选都会展示服务返回的商品信息和原始来源。\n\n**这是界面示例，不构成商品推荐。** 当前没有真实商品、报价或体验证据。';
    reply.candidates = ['A', 'B', 'C'].map(letter => ({ id: `demo-${letter}`, title: `候选型号 ${letter} · 界面占位`, source: 'demo' }));
    reply.features = ['依据实际用途比较', '保留来源与价格口径'];
  } else {
    reply.answer = '先从你的使用场景出发。正式服务会判断需求是否充分，必要时只追问最影响选择的一个问题。\n\n你也可以把知乎公开问答中的使用体验纳入研究。下方展示授权流程，点击后可查看候选卡片案例。';
    reply.phase = 'awaiting_zhihu_consent';
  }
  return reply;
}
export function waitForDemo(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
    const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve(); }, 550);
    if (signal.aborted) abort();
    else signal.addEventListener('abort', abort, { once: true });
  });
}
