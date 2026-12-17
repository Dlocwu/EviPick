import { useRef, type KeyboardEvent } from 'react';
import { Icon } from './Icon';

export function Composer({ value, onChange, onSend, busy, onStop, source, disabled, demo }: {
  value: string; onChange: (value: string) => void; onSend: (message: string) => boolean;
  busy: boolean; onStop: () => void; source: string; disabled: boolean; demo: boolean;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  function submit() { if (!busy && !disabled && value.trim() && onSend(value.trim())) onChange(''); }
  function keyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(); }
  }
  return <form className="composer-area" onSubmit={event => { event.preventDefault(); submit(); }}>
    <div className="composer"><label className="sr-only" htmlFor="message">描述你的购物需求</label>
      <textarea id="message" ref={input} rows={2} value={value} maxLength={4000} disabled={disabled}
        onChange={event => onChange(event.target.value)} onKeyDown={keyDown}
        placeholder="例如：想买一副通勤耳机，比较在意降噪和佩戴舒适……" />
      <div className="composer-tools"><div className="source-choice"><Icon name="globe" /><span>商品来源</span><span className="source-pill">{source}</span></div>
        {busy ? <button className="send stop-button" type="button" onClick={onStop} aria-label="停止等待回复"><Icon name="stop" /></button>
          : <button className="send" type="submit" disabled={disabled || !value.trim()} aria-label="发送需求"><Icon name="up" /></button>}
      </div>
    </div>
    <p className="footnote">{demo ? '界面演示模式 · 内容为占位示例，不查询外部平台。' : 'EviPick 帮你做决定 · 商品信息以来源为准。Enter 发送，Shift + Enter 换行。'}</p>
  </form>;
}
