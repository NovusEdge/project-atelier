import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { remarkCites } from "../bundle/cites";
import { safeUrl } from "../bundle/load";

/**
 * Text an agent wrote. A bundle can come from an outsider, so nothing in it reaches the network
 * or leaves the page unasked: react-markdown renders no raw HTML, an image is shown as its alt
 * text because loading it would tell its host who is reading, and a link is kept only when it
 * points inside this page or is http or https.
 */
export function Markdown({ text, known }: { text: string; known: ReadonlyMap<string, string> }) {
  return (
    <div className="prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkCites(known)]}
        components={{
          img: ({ alt }) => <span>{alt}</span>,
          a: ({ href, children }) => {
            if (href?.startsWith("#")) return <a href={href}>{children}</a>;
            const url = safeUrl(href);
            if (!url) return <>{children}</>;
            return (
              <a href={url} target="_blank" rel="noreferrer">
                {children}
              </a>
            );
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
