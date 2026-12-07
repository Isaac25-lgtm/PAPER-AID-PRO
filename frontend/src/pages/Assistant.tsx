import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MessageSquarePlus, Send, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { AssistantBubble } from "@/components/AssistantReply";
import { AIError } from "@/components/GroundedAnswerView";
import { Container } from "@/components/Layout";
import { Alert, Button, Card, EmptyState, PageHeader, Spinner, Textarea } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { orderTurns, type AssistantConversation, type AssistantMessage } from "@/lib/generator";

interface ConversationDetail extends AssistantConversation {
  messages: AssistantMessage[];
}

export { ReplyText } from "@/components/AssistantReply";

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
    refetchOnWindowFocus: true, // a message sent from the floating chat in another tab shows up here (PA13)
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
  const messages = id ? orderTurns(detail.data?.messages ?? []) : [];
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [messages.length, pending]);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const content = draft.trim();
    if (content && !send.isPending && ready) send.mutate(content);
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter while an input method is composing (Chinese, Japanese, Korean...) confirms the text, never sends (RG24).
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };
  // Sending needs an affirmative answer from the server; loading, failure and "off" all keep it closed (PA03).
  const ready = status.data?.ai === true;
  const aiOff = status.data && !status.data.ai;

  return (
    <Container>
      <PageHeader
        title="PaperAid AI"
        subtitle="Ask about your research and writing: topics, objectives, designs, sampling, analysis, structure and style. When it states what research found, it cites papers from your library, linked so you can check them."
        actions={<Button variant="secondary" size="sm" onClick={() => create.mutate()} loading={create.isPending}><MessageSquarePlus className="h-4 w-4" /> New conversation</Button>}
      />
      {status.isError && (
        <div className="mb-4">
          <Alert kind="error" title="Could not check whether PaperAid AI is available">
            <Button variant="secondary" size="sm" onClick={() => void status.refetch()}>Try again</Button>
          </Alert>
        </div>
      )}
      {aiOff && (
        <div className="mb-4">
          <Alert kind="info" title={status.data?.enabled ? "AI is not available for your account yet" : "PaperAid AI is switched off for now"}>
            PaperAid AI starts answering once it is switched on. Your conversations are kept.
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
            {messages.map((m) => <AssistantBubble key={m.id} message={m} />)}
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
              placeholder="Ask a question (Enter to send, Shift+Enter for a new line)" disabled={!ready} />
            <Button type="submit" loading={send.isPending} disabled={!draft.trim() || !ready} aria-label="Send"><Send className="h-4 w-4" /></Button>
          </form>
        </Card>
      </div>
    </Container>
  );
}
