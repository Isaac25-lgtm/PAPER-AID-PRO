import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Maximize2, MessageSquarePlus, MessagesSquare, Send, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useLocation } from "react-router";

import { AssistantBubble } from "@/components/AssistantReply";
import { AIError } from "@/components/GroundedAnswerView";
import { Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { AssistantConversation, AssistantMessage } from "@/lib/generator";

interface ConversationDetail extends AssistantConversation {
  messages: AssistantMessage[];
}

const SHOWN = 60; // the newest messages the panel shows; the full page shows the rest
// While the button is on screen, the section guide's pill and panel sit above it instead of under it.
const DOCK = "--assistant-dock";
const DOCK_HEIGHT = "3.5rem"; // the button (2.75rem) and a gap
const storeKey = (userId: string) => `paperaid.assistant.widget.${userId}`;

function readStored(userId: string | undefined): string | null {
  if (!userId) return null;
  try {
    return window.localStorage.getItem(storeKey(userId));
  } catch {
    return null;
  }
}

/** PaperAid AI as a floating chat on every signed-in page (not on the full PaperAid AI page, which is the same
 * conversation on a larger canvas). The panel keeps its conversation between pages and visits; "New conversation"
 * starts another; the full page lists them all. Same API, rules and limits as the page: replies cite only papers in
 * the person's library, each question carries a client id so a retry never asks twice, and nothing is sent while the
 * assistant is switched off. */
export function AssistantWidget() {
  const { user } = useAuth();
  const location = useLocation();
  const queryClient = useQueryClient();
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(() => readStored(user?.id));
  const latest = useRef(conversationId);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const attempt = useRef<{ content: string; clientId: string } | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);

  const remember = (id: string | null) => {
    latest.current = id;
    setConversationId(id);
    if (!user) return;
    try {
      if (id) window.localStorage.setItem(storeKey(user.id), id);
      else window.localStorage.removeItem(storeKey(user.id));
    } catch {
      /* storage unavailable: the conversation lasts for this visit */
    }
  };

  const status = useQuery({
    queryKey: ["assistant-status"],
    queryFn: () => api.get<{ ai: boolean; enabled: boolean }>("/assistant/status"),
    enabled: open,
  });
  const detail = useQuery({
    queryKey: ["assistant-conversation", conversationId],
    queryFn: () => api.get<ConversationDetail>(`/assistant/conversations/${conversationId}`),
    enabled: open && Boolean(conversationId),
  });
  // A conversation deleted on the full page: start afresh rather than show an error.
  useEffect(() => {
    if (detail.error instanceof ApiError && detail.error.status === 404) remember(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail.error]);

  const send = useMutation({
    mutationFn: async (content: string) => {
      let id = latest.current;
      if (!id) {
        id = (await api.post<AssistantConversation>("/assistant/conversations")).id;
        remember(id);
      }
      if (attempt.current?.content !== content) attempt.current = { content, clientId: crypto.randomUUID() };
      await api.post(`/assistant/conversations/${id}/messages`, { content, client_id: attempt.current.clientId });
    },
    onMutate: (content) => setPending(content),
    onSuccess: () => {
      setDraft("");
      attempt.current = null;
    },
    onSettled: async () => {
      // The question is stored even when the model fails, so the conversation is reloaded either way.
      const id = latest.current;
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["assistant-conversations"] }),
        id ? queryClient.invalidateQueries({ queryKey: ["assistant-conversation", id] }) : undefined,
      ]);
      setPending(null);
    },
  });

  const messages = conversationId ? (detail.data?.messages ?? []).slice(-SHOWN) : [];
  useEffect(() => {
    if (open) end.current?.scrollIntoView?.({ block: "end" });
  }, [open, messages.length, pending]);
  useEffect(() => {
    if (open) input.current?.focus();
  }, [open]);

  const shown = Boolean(user) && !location.pathname.startsWith("/assistant");
  useEffect(() => {
    if (!shown) return;
    const rootStyle = document.documentElement.style;
    rootStyle.setProperty(DOCK, DOCK_HEIGHT);
    return () => {
      rootStyle.removeProperty(DOCK);
    };
  }, [shown]);

  if (!shown) return null;

  const close = () => {
    setOpen(false);
    button.current?.focus();
  };
  const aiOff = status.data ? !status.data.ai : false;
  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const content = draft.trim();
    if (content && !send.isPending && !aiOff) send.mutate(content);
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter while an input method is composing confirms the text, never sends (RG24).
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };
  const fresh = () => {
    remember(null);
    send.reset();
    setDraft("");
    input.current?.focus();
  };

  return (
    <div className="fixed bottom-4 right-4 z-40 flex flex-col items-end gap-3 print:hidden" onKeyDown={(e) => e.key === "Escape" && open && close()}>
      {open && (
        <section
          id={panelId}
          role="dialog"
          aria-label="PaperAid AI"
          className="flex h-[min(560px,calc(100vh-6.5rem))] w-[min(380px,calc(100vw-2rem))] flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl"
        >
          <header className="flex items-center gap-2 border-b border-slate-200 px-3 py-2">
            <MessagesSquare className="h-4 w-4 text-brand-600" aria-hidden />
            <h2 className="flex-1 text-sm font-semibold text-slate-950">PaperAid AI</h2>
            <button type="button" onClick={fresh} className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900" aria-label="New conversation" title="New conversation">
              <MessageSquarePlus className="h-4 w-4" />
            </button>
            <Link
              to={conversationId ? `/assistant/${conversationId}` : "/assistant"}
              onClick={() => setOpen(false)}
              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
              aria-label="Open the full PaperAid AI page"
              title="Open the full page"
            >
              <Maximize2 className="h-4 w-4" />
            </Link>
            <button type="button" onClick={close} className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900" aria-label="Close PaperAid AI">
              <X className="h-4 w-4" />
            </button>
          </header>

          <div className="flex-1 space-y-3 overflow-y-auto px-3 py-3" role="log" aria-live="polite" aria-label="Conversation">
            {aiOff && (
              <p className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-600">
                {status.data?.enabled ? "AI is not available for your account yet." : "PaperAid AI is switched off for now."} Your conversations are kept.
              </p>
            )}
            {conversationId && detail.isLoading && <Spinner />}
            {messages.length === 0 && !pending && !detail.isLoading && (
              <p className="text-sm text-slate-500">
                Ask about your research and writing: topics, objectives, designs, sampling, analysis or style. When it says what research found, it cites papers from your library.
              </p>
            )}
            {messages.map((m) => <AssistantBubble key={m.id} message={m} />)}
            {pending && (
              <>
                <div className="ml-auto max-w-[85%] rounded-lg bg-slate-900 px-3 py-2 text-sm text-white"><p className="whitespace-pre-wrap">{pending}</p></div>
                <Spinner label="Thinking" />
              </>
            )}
            {send.error && <AIError error={send.error} />}
            <div ref={end} />
          </div>

          <form onSubmit={submit} className="flex items-end gap-2 border-t border-slate-200 p-2">
            <label htmlFor={`${panelId}-input`} className="sr-only">Your message</label>
            <textarea
              ref={input}
              id={`${panelId}-input`}
              rows={2}
              maxLength={4000}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKey}
              placeholder="Ask a question (Enter to send)"
              disabled={aiOff}
              className="w-full resize-none rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-400 focus:outline-none focus:ring-2 focus:ring-brand-100 disabled:cursor-not-allowed disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={!draft.trim() || aiOff || send.isPending}
              aria-label="Send"
              className="mb-0.5 rounded-lg bg-slate-900 p-2 text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Send className="h-4 w-4" />
            </button>
          </form>
        </section>
      )}
      <button
        ref={button}
        type="button"
        onClick={() => (open ? close() : setOpen(true))}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label={open ? "Close PaperAid AI" : undefined}
        className="flex h-11 items-center gap-2 rounded-full bg-brand-500 pl-3.5 pr-4 text-sm font-semibold text-white shadow-lg transition hover:bg-brand-600 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-500"
      >
        {open ? <X className="h-4 w-4" aria-hidden /> : <MessagesSquare className="h-4 w-4" aria-hidden />}
        {open ? "Close" : "Ask PaperAid AI"}
      </button>
    </div>
  );
}
