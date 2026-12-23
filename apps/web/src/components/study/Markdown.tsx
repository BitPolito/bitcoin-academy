import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

/**
 * Text written by the model. An image would be loaded from any site the text
 * names, and the app serves none, so only its description is shown.
 */
export function Markdown({ children }: { children: string }) {
  return (
    <div className="md-prose">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ img: ({ alt }) => <>{alt}</> }}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
