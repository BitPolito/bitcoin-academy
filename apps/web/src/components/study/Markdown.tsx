import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

/** A bare address in the text is a link too, to "http://" or "mailto:" plus that address. */
function isAddress(text: string, href: string): boolean {
  return ['', 'http://', 'mailto:'].some((prefix) => {
    try {
      return new URL(prefix + text).href === new URL(href).href;
    } catch {
      return false; // not an address
    }
  });
}

/**
 * Text written by the model or taken from a document. An image would be loaded from any site
 * the text names, and a link would lead there: only their text is shown.
 */
export function Markdown({ children }: { children: string }) {
  return (
    <div className="md-prose break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          img: ({ alt }) => <>{alt}</>,
          a: ({ href, children: text }) => (
            <>
              {text}
              {href && !href.startsWith('#') && !isAddress(String(text), href) && ` (${href})`}
            </>
          ),
          // The glossary of a lesson has one term on each line.
          p: ({ children: text }) => <p className="whitespace-pre-line">{text}</p>,
          table: ({ children: rows }) => (
            <div className="overflow-x-auto mb-3">
              <table className="text-left [&_:is(th,td)]:border [&_:is(th,td)]:border-current/20 [&_:is(th,td)]:px-2 [&_:is(th,td)]:py-1">
                {rows}
              </table>
            </div>
          ),
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
