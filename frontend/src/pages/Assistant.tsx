import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MessageSquarePlus, Send, Trash2 } from "lucide-react";
import { Fragment, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { AIError } from "@/components/GroundedAnswerView";
import { Container } from "@/components/Layout";
import { Alert, Button, Card, EmptyState, PageHeader, Spinner, Textarea } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { AssistantCitation, AssistantConversation, AssistantMessage } from "@/lib/generator";

interface ConversationDetail extends AssistantConversation {
  messages: AssistantMessage[];
}

/** The reply with each [E1] marker linked to the library paper it cites. */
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
          <Link key={i} to={`/papers/${citation.paper_id}`} title={citation.title} aria-label={`Source ${citation.marker.slice(1)}: ${citation.title}`} className="mx-0.5 align-super text-xs font-semibold text-brand-700 hover:underline">
            {citation.marker.slice(1)}
          </Link>
        );
      })}
    </p>
  );
}

/** The AI assistant: conversations about research and writing that cite only papers in the person's library. */
export default function AssistantPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["assistant-status"], queryFn: () => api.get<{ ai: boolean; enabled: boolean }>("/assistant/status") });
  const list = useQuery({ queryKey: ["assistant-conversations"], queryFn: () => api.get<AssistantConversation[]>("/assistant/conversations") });
  const detail = useQuery({
    queryKey: ["assistant-conversation", id],
    queryFn: () => api.get<ConversationDetail>(`/assistant/conversations/${id}`),
    enabled: Boolean(id),
  });
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  // A conversation created for the first message is kept even if that message fails (audit RG18).
  const created = useRef<string | null>(null);
  // One client id per question: sending the same question again after a failure never asks twice.
  const attempt = useRef<{ content: string; clientId: string } | null>(null);

  const create = useMutation({
    mutationFn: () => api.post<AssistantConversation>("/assistant/conversations"),
    onSuccess: (c) => {
      void queryClient.invalidateQueries({ queryKey: ["assistant-conversations"] });
      navigate(`/assistant/${c.id}`);
    },
  });
  const send = useMutation({
    mutationFn: async (content: string) => {
      let conversationId = id ?? created.current;
      if (!conversationId) {
        conversationId = (await api.post<AssistantConversation>("/assistant/conversations")).id;
        created.current = conversationId;
      }
      if (attempt.current?.content !== content) attempt.current = { content, clientId: crypto.randomUUID() };
      await api.post(`/assistant/conversations/${conversationId}/messages`, { content, client_id: attempt.current.clientId });
      return conversationId;
    },
    onMutate: (content) => setPending(content),
    onSuccess: () => {
      setDraft("");
      attempt.current = null;
    },
    onSettled: async () => {
      // The question is stored even when the model fails, so the conversation is reloaded either way.
      const conversationId = id ?? created.current;
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["assistant-conversations"] }),
        conversationId ? queryClient.invalidateQueries({ queryKey: ["assistant-conversation", conversationId] }) : undefined,
      ]);
      setPending(null);
      if (conversationId && conversationId !== id) navigate(`/assistant/${conversationId}`);
    },
  });
  const remove = useMutation({
    mutationFn: (conversationId: string) => api.delete(`/assistant/conversations/${conversationId}`),
    onSuccess: (_, conversationId) => {
      void queryClient.invalidateQueries({ queryKey: ["assistant-conversations"] });
      if (conversationId === id) navigate("/assistant");
    },
  });

  useEffect(() => {
    if (id) created.current = null;
  }, [id]);
  const messages = id ? detail.data?.messages ?? [] : [];
  useEffect(() => end.current?.scrollIntoView?.({ block: "end" }), [messages.length, pending]);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const content = draft.trim();
    if (content && !send.isPending) send.mutate(content);
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter while an input method is composing (Chinese, Japanese, Korean...) confirms the text, never sends (RG24).
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };
  const aiOff = status.data && !status.data.ai;

  return (
    <Container>
      <PageHeader
        title="Assistant"
        subtitle="Ask about your research and writing: topics, objectives, designs, sampling, analysis, structure and style. When it states what research found, it cites papers from your library, linked so you can check them."
        actions={<Button variant="secondary" size="sm" onClick={() => create.mutate()} loading={create.isPending}><MessageSquarePlus className="h-4 w-4" /> New conversation</Button>}
      />
      {aiOff && (
        <div className="mb-4">
          <Alert kind="info" title={status.data?.enabled ? "AI is not available for your account yet" : "The assistant is switched off for now"}>
            The assistant starts answering once it is switched on. Your conversations are kept.
          </Alert>
        </div>
      )}
      <div className="grid gap-6 lg:grid-cols-[260px_minmax(0,1fr)]">
        <nav aria-label="Conversations">
          {list.isLoading && <Spinner />}
          {list.error && <Alert kind="error">{errorMessage(list.error)}</Alert>}
          {list.data?.length === 0 && <p className="text-sm text-slate-500">No conversations yet.</p>}
          <ul className="space-y-1">
            {list.data?.map((c) => (
              <li key={c.id} className="group flex items-center gap-1">
                <Link to={`/assistant/${c.id}`} aria-current={c.id === id ? "page" : undefined}
                  className={`min-w-0 flex-1 rounded-lg px-3 py-2 text-sm ${c.id === id ? "bg-slate-100 font-medium text-slate-950" : "text-slate-700 hover:bg-slate-50"}`}>
                  <span className="block truncate">{c.title}</span>
                  <span className="block text-xs text-slate-500">{relativeTime(c.updated_at)}</span>
                </Link>
                <button type="button" aria-label={`Delete ${c.title}`} className="rounded p-1 text-slate-400 hover:text-red-600"
                  onClick={() => { if (window.confirm("Delete this conversation?")) remove.mutate(c.id); }}>
                  <Trash2 className="h-4 w-4" />
                </button>
              </li>
            ))}
          </ul>
        </nav>
        <Card className="flex min-h-[420px] flex-col p-0">
          <div className="flex-1 space-y-4 overflow-y-auto p-5" role="log" aria-live="polite" aria-label="Conversation">
            {id && detail.isLoading && <Spinner />}
            {id && detail.error && <Alert kind="error">{errorMessage(detail.error)}</Alert>}
            {messages.length === 0 && !pending && !detail.isLoading && (
              <EmptyState title="Ask anything about your research">For example: "Help me narrow my topic", "Which design suits these objectives?" or "What does my library say about distance and uptake?"</EmptyState>
            )}
            {messages.map((m) => (
              <div key={m.id} className={m.role === "user" ? "ml-auto max-w-[85%] rounded-lg bg-slate-900 px-4 py-2 text-sm text-white" : "max-w-[90%] text-sm text-slate-800"}>
                {m.role === "user" ? <p className="whitespace-pre-wrap">{m.content}</p> : <ReplyText content={m.content} citations={m.citations} />}
                {m.role === "assistant" && m.model && <p className="mt-1 text-[11px] uppercase tracking-wide text-slate-400">AI-generated; check it before you rely on it</p>}
                {m.citations.length > 0 && (
                  <ol className="mt-2 space-y-0.5 border-l-2 border-slate-200 pl-3 text-xs text-slate-600">
                    {m.citations.map((c) => (
                      <li key={c.marker}><span className="font-semibold" aria-hidden>{c.marker.slice(1)}.</span> <Link to={`/papers/${c.paper_id}`} className="hover:underline">{c.title}</Link>{c.year ? ` (${c.year})` : ""}</li>
                    ))}
                  </ol>
                )}
              </div>
            ))}
            {pending && (
              <>
                <div className="ml-auto max-w-[85%] rounded-lg bg-slate-900 px-4 py-2 text-sm text-white"><p className="whitespace-pre-wrap">{pending}</p></div>
                <Spinner label="Thinking" />
              </>
            )}
            {send.error && <AIError error={send.error} />}
            <div ref={end} />
          </div>
          <form onSubmit={submit} className="flex items-end gap-2 border-t border-slate-200 p-3">
            <label htmlFor="assistant-input" className="sr-only">Your message</label>
            <Textarea id="assistant-input" rows={2} maxLength={4000} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={onKey}
              placeholder="Ask a question (Enter to send, Shift+Enter for a new line)" disabled={Boolean(aiOff)} />
            <Button type="submit" loading={send.isPending} disabled={!draft.trim() || Boolean(aiOff)} aria-label="Send"><Send className="h-4 w-4" /></Button>
          </form>
        </Card>
      </div>
    </Container>
  );
}
