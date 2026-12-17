import ReactMarkdown from 'react-markdown';
import { safeUrl } from '../lib/normalize';

export function AnswerText({ text, mock = false }: { text: string; mock?: boolean }) {
  return <div className="answer-text"><ReactMarkdown skipHtml urlTransform={url => safeUrl(url) || ''}
    components={{
      a: ({ href, children }) => !mock && safeUrl(href)
        ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
        : <span>{children}</span>,
      img: () => null,
    }}>{text}</ReactMarkdown></div>;
}
