// The floating assistant: a button on every signed-in page that opens the same conversations as the Assistant page.
// Every reply here is a UI fixture, not research output.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  responses: {} as Record<string, unknown>,
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: {
    get: (path: string) => {
      calls.gets.push(path);
      return Promise.resolve(calls.responses[path]);
    },
    post: (path: string, body: unknown) => {
      calls.posts.push({ path, body });
      return Promise.resolve(calls.responses[`POST ${path}`] ?? {});
    },
  },
}));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", name: "Grace", role: "user", preferences: {} }, loading: false }) }));

const { AssistantWidget } = await import("@/components/AssistantWidget");

function show(path = "/library") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="*" element={<AssistantWidget />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  calls.gets = [];
  calls.posts = [];
  calls.responses = { "/assistant/status": { ai: true, enabled: true } };
  window.localStorage.clear();
});

describe("floating assistant", () => {
  it("stays a button until opened, and asks the server for nothing meanwhile", async () => {
    show();
    const open = screen.getByRole("button", { name: "Ask PaperAid AI" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls.gets).toEqual([]);
    await userEvent.click(open);
    expect(screen.getByRole("dialog", { name: "PaperAid AI" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your message")).toHaveFocus();
  });

  it("starts a conversation, sends with a client id, remembers it, and shows the AI-labelled reply", async () => {
    calls.responses["POST /assistant/conversations"] = { id: "c7", title: "New conversation", updated_at: "" };
    calls.responses["/assistant/conversations/c7"] = {
      id: "c7",
      title: "Sampling",
      updated_at: "",
      messages: [
        { id: "m1", role: "user", content: "How should I sample?", citations: [], created_at: "" },
        { id: "m2", role: "assistant", content: "Use stratified sampling.", citations: [], model: "deepseek-flash", created_at: "" },
      ],
    };
    show();
    await userEvent.click(screen.getByRole("button", { name: "Ask PaperAid AI" }));
    await userEvent.type(screen.getByLabelText("Your message"), "How should I sample?{Enter}");
    expect(calls.posts[0]!.path).toBe("/assistant/conversations");
    expect(calls.posts[1]).toEqual({ path: "/assistant/conversations/c7/messages", body: { content: "How should I sample?", client_id: expect.any(String) } });
    expect(await screen.findByText("Use stratified sampling.")).toBeInTheDocument();
    expect(screen.getByText(/AI-generated/)).toBeInTheDocument();
    expect(window.localStorage.getItem("paperaid.assistant.widget.u1")).toBe("c7"); // the same chat on the next page
    expect(screen.getByRole("link", { name: "Open the full PaperAid AI page" })).toHaveAttribute("href", "/assistant/c7");
  });

  it("says when the assistant is off and sends nothing", async () => {
    calls.responses["/assistant/status"] = { ai: false, enabled: false };
    show();
    await userEvent.click(screen.getByRole("button", { name: "Ask PaperAid AI" }));
    expect(await screen.findByText(/switched off for now/)).toBeInTheDocument();
    expect(screen.getByLabelText("Your message")).toBeDisabled();
    expect(calls.posts).toEqual([]);
  });

  it("closes with Escape and returns focus to its button", async () => {
    show();
    const open = screen.getByRole("button", { name: "Ask PaperAid AI" });
    await userEvent.click(open);
    fireEvent.keyDown(screen.getByLabelText("Your message"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Ask PaperAid AI" })).toHaveFocus();
  });

  it("never sends while an input method is composing", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: "Ask PaperAid AI" }));
    const input = screen.getByLabelText("Your message");
    await userEvent.type(input, "你好");
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(calls.posts).toEqual([]);
  });

  it("moves the page guide above itself while it is on screen", () => {
    const view = show();
    expect(document.documentElement.style.getPropertyValue("--assistant-dock")).toBe("3.5rem");
    view.unmount();
    expect(document.documentElement.style.getPropertyValue("--assistant-dock")).toBe("");
  });

  it("is not shown on the full PaperAid AI page", () => {
    show("/assistant/c1");
    expect(screen.queryByRole("button", { name: "Ask PaperAid AI" })).toBeNull();
  });
});
