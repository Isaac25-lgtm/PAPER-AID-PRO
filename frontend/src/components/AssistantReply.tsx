import { Fragment } from "react";
import { Link } from "react-router";

import type { AssistantCitation, AssistantMessage } from "@/lib/generator";

/** The reply with each [E1] marker linked to the library paper it cites; markers it was not given are dropped. */
export function ReplyText({ content, citations }: { content: string; citations: AssistantCitation[] }) {
  const byMarker = new Map(citations.map((c) => [c.marker, c]));
  const parts = content.split(/(\[E\d{1,2}\])/g);
  return (
    <p className="whitespace-pre-wrap">
      {parts.map((part, i) => {
        const cited = /^\[(E\d{1,2})\]$/.exec(part);
        const citation = cited?.[1] ? byMarker.get(cited[1]) : undefined;
        if (!cited) return <Fragment key={i}>{part}</Fragment>;
        if (!citation) return null;
        return (
          <Link
            key={i}
            to={`/papers/${citation.paper_id}`}
            title={citation.title}
            aria-label={`Source ${citation.marker.slice(1)}: ${citation.title}`}
            className="mx-0.5 align-super text-xs font-semibold text-brand-700 hover:underline"
          >
            {citation.marker.slice(1)}
          </Link>
        );
      })}
    </p>
  );
}

/** One message as the assistant shows it: the question, or the reply with its sources and the AI label. */
export function AssistantBubble({ message }: { message: AssistantMessage }) {
  if (message.role === "user") {
    return (
      <div className="ml-auto max-w-[85%] rounded-lg bg-slate-900 px-3 py-2 text-sm text-white">
        <p className="whitespace-pre-wrap">{message.content}</p>
      </div>
    );
  }
  return (
    <div className="max-w-[92%] text-sm text-slate-800">
      <ReplyText content={message.content} citations={message.citations} />
      {message.citations.length > 0 && (
        <ol className="mt-2 space-y-0.5 border-l-2 border-slate-200 pl-3 text-xs text-slate-600">
          {message.citations.map((c) => (
            <li key={c.marker}>
              <span className="font-semibold" aria-hidden>{c.marker.slice(1)}.</span>{" "}
              <Link to={`/papers/${c.paper_id}`} className="hover:underline">{c.title}</Link>
              {c.year ? ` (${c.year})` : ""}
            </li>
          ))}
        </ol>
      )}
      {message.model && <p className="mt-1 text-[11px] uppercase tracking-wide text-slate-400">AI-generated; check it before you rely on it</p>}
    </div>
  );
}
