import { useEffect, useState } from 'react';
import type { QuickReplies as QuickRepliesData } from '../types';
import { Icon } from './Icon';

const dimensionLabels: Record<string, string> = {
  cost_performance: '性价比',
  performance: '性能',
  brand_quality: '品质',
  experience_reputation: '口碑',
  imaging: '影像',
  design: '设计',
};

export function QuickReplies({ data, onSend, disabled }: {
  data: QuickRepliesData; onSend: (message: string) => void; disabled: boolean;
}) {
  const [answers, setAnswers] = useState<Record<string, string[]>>({});
  const [selectedReply, setSelectedReply] = useState<string | null>(null);
  const [failedAvatars, setFailedAvatars] = useState<Record<string, boolean>>({});
  useEffect(() => { setAnswers({}); setSelectedReply(null); setFailedAvatars({}); }, [data]);

  if (data.kind === 'cold_start_questions' && data.questions?.length) {
    const questions = data.questions;
    const complete = questions.every(question => (answers[question.id] || []).length > 0);
    const toggleOption = (question: typeof questions[number], label: string, index: number) => {
      const multi = question.multi ?? index === 0;
      setAnswers(previous => {
        const current = previous[question.id] || [];
        if (!multi) return { ...previous, [question.id]: [label] };
        const next = current.includes(label) ? current.filter(item => item !== label) : [...current, label];
        return { ...previous, [question.id]: next };
      });
    };
    return <section className="quick-replies" aria-label="快速选择">
      {questions.map((question, questionIndex) => {
        const multi = question.multi ?? questionIndex === 0;
        const selectedLabels = answers[question.id] || [];
        return <div className="quick-reply-group" key={question.id}>
          <span className="quick-reply-label">{question.question}{multi && <em className="quick-reply-multi">可多选</em>}</span>
          <div className="choice-cards">
            {question.options.map(option => {
              const selected = selectedLabels.includes(option.label);
              return <button type="button" className={`choice-card ${selected ? 'selected' : ''}`} key={option.label}
                aria-pressed={selected} disabled={disabled}
                onClick={() => toggleOption(question, option.label, questionIndex)}>
                <strong>{option.label}</strong>
                {option.subtitle && <small>{option.subtitle}</small>}
                {selected && <span className="choice-check"><Icon name="check" /></span>}
              </button>;
            })}
          </div>
        </div>;
      })}
      <div className="quick-replies-actions">
        <span className="quick-replies-hint">{complete ? '选好了，继续看博主推荐' : '第一题可多选，每道题至少选一项'}</span>
        <button type="button" className="primary quick-replies-confirm" disabled={disabled || !complete}
          onClick={() => onSend(questions.map(question => (answers[question.id] || []).join('、')).join('，'))}>
          继续
        </button>
      </div>
    </section>;
  }

  if (data.kind === 'persona_selection' && data.options?.length) {
    const options = data.options;
    const selected = options.find(option => option.reply === selectedReply) || null;
    const displayMatch = (option: typeof options[number]): number | null => {
      if (typeof option.matchScore !== 'number') return null;
      return Math.round(Math.max(0, Math.min(1, option.matchScore)) * 100);
    };
    return <section className="quick-replies" aria-label="选择角色">
      <div className="persona-options">
        {options.map(option => {
          const active = selectedReply === option.reply;
          const name = option.name || `角色 ${option.index}`;
          const typeLabel = option.dominantDimension ? dimensionLabels[option.dominantDimension] : '';
          const quote = option.catchphrase || option.tagline;
          const match = displayMatch(option);
          const avatar = option.avatar || (option.personaId ? `/avatars/${option.personaId}.jpg` : '');
          const showImage = !!avatar && !failedAvatars[option.reply];
          return <button type="button" className={`persona-option ${active ? 'selected' : ''}`} key={option.reply}
            aria-pressed={active} disabled={disabled} title={option.tagline || name}
            onClick={() => setSelectedReply(option.reply)}>
            {active && <span className="persona-check"><Icon name="check" /></span>}
            <span className="persona-avatar">
              {showImage ? <img src={avatar} alt="" loading="lazy"
                onError={() => setFailedAvatars(previous => ({ ...previous, [option.reply]: true }))} />
                : name.slice(0, 1)}
            </span>
            <span className="persona-head">
              <strong>{name}</strong>
              {typeLabel && <em className="persona-type">{typeLabel}</em>}
            </span>
            {quote && <span className="persona-quote">“{quote}”</span>}
            {!!option.tags.length && <span className="persona-tags">
              {option.tags.slice(0, 3).map(tag => <span key={tag}>{tag}</span>)}
            </span>}
            {match !== null && <span className="persona-match">
              <span className="persona-match-bar"><i style={{ width: `${match}%` }} /></span>
              <small>匹配度 {match}%</small>
            </span>}
          </button>;
        })}
      </div>
      <div className="quick-replies-actions">
        <span className="quick-replies-hint">{selected ? `已选「${selected.name}」` : '点一张卡片选中，再确认'}</span>
        <button type="button" className="primary quick-replies-confirm" disabled={disabled || !selected}
          onClick={() => selected && onSend(selected.reply)}>
          {selected ? selected.name : '选一位博主'}
        </button>
      </div>
    </section>;
  }
  return null;
}
