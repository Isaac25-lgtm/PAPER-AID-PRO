// The research proposal generator and the AI assistant: what is sent, what is shown, and plain notices while AI is
// not connected. Every reply and plan here is a fixture for the UI, not research output.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { GeneratorStatus, ProposalPlan, ResearchProject } from "@/lib/generator";

const calls = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  puts: [] as { path: string; body: unknown }[],
  responses: {} as Record<string, unknown>,
  postError: null as unknown,
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: {
    get: (path: string) => Promise.resolve(calls.responses[path]),
    post: (path: string, body: unknown) => {
      calls.posts.push({ path, body });
      if (calls.postError && path.endsWith("/messages")) return Promise.reject(calls.postError);
      return Promise.resolve(calls.responses[`POST ${path}`] ?? {});
    },
    put: (path: string, body: unknown) => {
      calls.puts.push({ path, body });
      return Promise.resolve(calls.responses[`PUT ${path}`] ?? calls.responses[path]);
    },
    delete: () => Promise.resolve(undefined),
  },
}));

vi.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", name: "Grace", role: "user", preferences: {} }, loading: false }) }));

const { default: GeneratorPage } = await import("@/pages/Generator");
const { default: GeneratorProjectPage } = await import("@/pages/GeneratorProject");
const { default: AssistantPage } = await import("@/pages/Assistant");

const STATUS: GeneratorStatus = {
  ai: true,
  enabled: true,
  guide: {
    id: "ucu-2018-v2",
    label: "Standard research guide",
    source: "Uganda Christian University's Academic Research Manual (April 2018)",
    words_per_page: 250,
    levels: [
      { key: "BACHELORS", label: "Bachelor's", pages: [10, 20], objectives: [2, 3], objectives_if_asked: 4 },
      { key: "PGD", label: "Postgraduate Diploma", pages: [15, 30], objectives: [2, 3], objectives_if_asked: 4 },
      { key: "MASTERS", label: "Master's", pages: [15, 30], objectives: [2, 3], objectives_if_asked: 4 },
      { key: "PHD", label: "PhD", pages: [25, 45], objectives: [2, 5], objectives_if_asked: 5 },
    ],
  },
};

const PLAN = {
  title: "Distance and vaccine completion in Mukono",
  problem: "Completion is low.",
  purpose: "To assess factors.",
  specific_objectives: ["To assess distance", "To assess cost", "To assess beliefs"],
  questions_kind: "QUESTIONS",
  research_questions: ["Does distance matter?", "Does cost matter?", "Do beliefs matter?"],
  primary_question: "",
  alternative_hypotheses: [],
  study_type: "QUANTITATIVE",
  design: "Cross-sectional",
  study_area: "Mukono",
  population: "Caregivers",
  sampling: "Simple random",
  sample_size: { method: "YAMANE", population: 2400, population_source: "District register", margin: 0.05, confidence: 95, proportion: 0.5, stated: null, rationale: "", design_effect: null, nonresponse_rate: null, adjustment_source: "" },
  inclusion: "",
  variables: { independent: [], dependent: [], intervening: [] },
  alignment: [],
  theory: "",
  scope: "",
  timeline_months: 6,
  research_gap: { known: "", missing: "", contribution: "", evidence: [] },
  gaps: [],
  questions_for_student: [],
  sampling_assumed: [],
} as ProposalPlan;

function project(over: Partial<ResearchProject> = {}): ResearchProject {
  return {
    id: "g1",
    title: PLAN.title,
    level: "MASTERS",
    plan_status: "draft",
    updated_at: new Date().toISOString(),
    inputs: { topic: PLAN.title, level: "MASTERS", programme: "", faculty: "", study_area: "", population: "", study_type: null, subject: "all", notes: "", population_size: 2400, population_source: "District register", expected_participants: null, design_effect: null, nonresponse_rate: null, sampling_adjustment_source: "", four_objectives: false },
    title_page: { student_name: "", reg_number: "", supervisor: "", submission_date: "", institution: "" },
    plan: PLAN,
    plan_version: 3,
    plan_review: {},
    guide_label: "Uganda Christian University's Academic Research Manual (April 2018)",
    citation_note: "The manual asks for APA 6th edition; PaperAid formats references in APA 7th edition.",
    problems: [],
    advice: [],
    sample: { size: 343, steps: "n = N / (1 + N e^2)", missing: "" },
    chapters: [
      { number: 1, title: "Introduction", document_id: null, written: false, blockers: [], needs_review: [] },
      { number: 2, title: "Literature Review", document_id: null, written: false, blockers: [], needs_review: [] },
      { number: 3, title: "Methodology", document_id: null, written: false, blockers: [], needs_review: [] },
    ],
    active_job: null,
    jobs: [],
    ...over,
  };
}

function wrap(ui: ReactNode, path: string, route: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={route} element={ui} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  calls.posts = [];
  calls.puts = [];
  calls.postError = null;
  calls.responses = { "/generator/status": STATUS, "/generator/projects": [], "/assistant/status": { ai: true, enabled: true }, "/assistant/conversations": [] };
});

describe("proposal generator: starting a proposal", () => {
  it("sends the study details and the title page, and shows the guide's bands for the level", async () => {
    calls.responses["POST /generator/projects"] = project();
    wrap(<GeneratorPage />, "/generator", "/generator");
    expect(await screen.findByText(/15 to 30 pages; 2 to 3 specific objectives \(4 if you ask\)/)).toBeInTheDocument();
    expect(screen.getByText(/following Uganda Christian University's Academic Research Manual/)).toBeInTheDocument(); // RG17
    const create = screen.getByRole("button", { name: /Create proposal/ });
    expect(create).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Topic"), "Malaria vaccine uptake in Mukono District");
    await userEvent.type(screen.getByLabelText(/Population size/), "2400");
    expect(create).toBeDisabled(); // a population figure needs its source (RG16)
    expect(screen.getByText("Say where your population figure comes from.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Where that figure comes from"), "District register, 2026");
    await userEvent.selectOptions(screen.getByLabelText("Field"), "health");
    await userEvent.type(screen.getByLabelText("Your name"), "Grace");
    await userEvent.click(create);
    const body = calls.posts[0]!.body as { inputs: Record<string, unknown>; title_page: Record<string, unknown> };
    expect(calls.posts[0]!.path).toBe("/generator/projects");
    expect(body.inputs).toMatchObject({ topic: "Malaria vaccine uptake in Mukono District", level: "MASTERS", population_size: 2400, population_source: "District register, 2026", subject: "health", study_type: null, four_objectives: false });
    expect(body.title_page).toMatchObject({ student_name: "Grace" });
    expect(await screen.findByText("Elsewhere")).toBeInTheDocument(); // opened the new proposal
  });

  it("offers four objectives below PhD only, and says when AI is not connected", async () => {
    calls.responses["/generator/status"] = { ...STATUS, ai: false };
    wrap(<GeneratorPage />, "/generator", "/generator");
    expect(await screen.findByText("AI is not available for your account yet")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /four specific objectives/ })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Level"), "PHD");
    expect(screen.queryByRole("checkbox", { name: /four specific objectives/ })).toBeNull();
    expect(screen.getByText(/2 to 5 specific objectives/)).toBeInTheDocument();
  });
});

describe("proposal generator: one proposal", () => {
  it("cannot approve a plan the guide rejects, and approves one it accepts", async () => {
    calls.responses["/generator/projects/g1"] = project({ problems: ["A Master's proposal has 3 specific objectives."] });
    const view = wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("Fix before approving")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Approve the plan/ })).toBeDisabled();
    view.unmount();

    calls.responses["/generator/projects/g1"] = project();
    calls.responses["POST /generator/projects/g1/plan/approve"] = project({ plan_status: "approved" });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    await userEvent.click(await screen.findByRole("button", { name: /Approve the plan/ }));
    expect(calls.posts.at(-1)).toEqual({ path: "/generator/projects/g1/plan/approve", body: { base_version: 3, acknowledged: false } });
    expect(await screen.findByText("Approved")).toBeInTheDocument();
  });

  it("saves the student's edit of the plan with the version it was based on", async () => {
    calls.responses["/generator/projects/g1"] = project();
    calls.responses["PUT /generator/projects/g1/plan"] = project({ plan_version: 4 });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    await userEvent.click(await screen.findByRole("button", { name: /Edit/ }));
    const objectives = screen.getByLabelText(/Specific objectives/);
    await userEvent.clear(objectives);
    await userEvent.type(objectives, "One{Enter}Two{Enter}{Enter}Three");
    await userEvent.click(screen.getByRole("button", { name: "Save the plan" }));
    const body = calls.puts[0]!.body as { plan: ProposalPlan; base_version: number };
    expect(body.base_version).toBe(3);
    expect(body.plan.specific_objectives).toEqual(["One", "Two", "Three"]);
    expect(body.plan.research_questions).toEqual(PLAN.research_questions);
  });

  it("writes chapters only from an approved plan, shows blockers and sections to review, and sends change requests", async () => {
    calls.responses["/generator/projects/g1"] = project({
      plan_status: "approved",
      chapters: [
        { number: 1, title: "Introduction", document_id: "d1", written: true, blockers: [], needs_review: ["1.5 Scope of the Study"] },
        { number: 2, title: "Literature Review", document_id: null, written: false, blockers: [], needs_review: [] },
        { number: 3, title: "Methodology", document_id: null, written: false, blockers: ["Give the population size for Yamane."], needs_review: [] },
      ],
    });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("1.5 Scope of the Study")).toBeInTheDocument();
    expect(screen.getByText("Give the population size for Yamane.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open in the editor/ })).toHaveAttribute("href", "/documents/d1");

    const rows = screen.getAllByText(/^Chapter \d:/).map((t) => t.closest("div.rounded-lg") as HTMLElement);
    expect(within(rows[2]!).getByRole("button", { name: /Write/ })).toBeDisabled(); // blocked
    await userEvent.click(within(rows[1]!).getByRole("button", { name: /Write/ }));
    expect(calls.posts.at(-1)).toEqual({ path: "/generator/projects/g1/jobs", body: { kind: "chapter", chapter: 2 } });

    await userEvent.click(within(rows[0]!).getByRole("button", { name: "Ask for changes" }));
    await userEvent.type(screen.getByLabelText(/What should change/), "In 1.5 Scope of the Study, name the district.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(calls.posts.at(-1)).toEqual({ path: "/generator/projects/g1/jobs", body: { kind: "revise", chapter: 1, request: "In 1.5 Scope of the Study, name the district." } });
  });

  it("shows the step in progress and holds every writing button while it runs", async () => {
    calls.responses["/generator/projects/g1"] = project({
      plan_status: "approved",
      active_job: { id: "j1", kind: "chapter", chapter: 1, request: "", status: "running", stage: "Reviewing", error: null, warnings: [], result: {}, created_at: "", finished_at: null },
    });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("PaperAid is working on Chapter 1")).toBeInTheDocument();
    expect(screen.getByText(/Reviewing\./)).toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: /^Write$/ })) expect(button).toBeDisabled();
    expect(screen.getByRole("button", { name: /Generate a new plan/ })).toBeDisabled();
  });

  it("calculates the sample size by code without AI, from the student's figures", async () => {
    calls.responses["/generator/status"] = { ...STATUS, ai: false };
    calls.responses["/generator/projects/g1"] = project({ plan: null, plan_status: "none", sample: null, plan_version: 0 });
    calls.responses["POST /generator/projects/g1/sample-size"] = { size: 343, steps: "2400 / (1 + 2400 x 0.05^2) = 343", missing: "" };
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByRole("button", { name: /Generate the plan/ })).toBeDisabled(); // AI not connected
    expect(screen.getByLabelText(/Population size \(N\)/)).toHaveValue(2400); // the student's own figure
    await userEvent.click(screen.getByRole("button", { name: /Calculate/ }));
    expect(calls.posts.at(-1)!.path).toBe("/generator/projects/g1/sample-size");
    expect((calls.posts.at(-1)!.body as { sample_size: { method: string; population: number } }).sample_size).toMatchObject({ method: "YAMANE", population: 2400 });
    expect(await screen.findByText("Sample size: 343")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use in the plan" })).toBeNull(); // no plan yet
  });
});

describe("proposal generator: audit regressions (Codex, December 2026)", () => {
  it("RG05/RG16: approval needs the student's confirmation of what the review raised and the settings assumed", async () => {
    calls.responses["/generator/projects/g1"] = project({
      plan_review: { approved: false, issues: ["The gap is not tied to the evidence."] },
      plan: { ...PLAN, sampling_assumed: ["a 5% margin of error"] },
    });
    calls.responses["POST /generator/projects/g1/plan/approve"] = project({ plan_status: "approved" });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("The gap is not tied to the evidence.")).toBeInTheDocument();
    expect(screen.getByText("a 5% margin of error")).toBeInTheDocument();
    const approve = screen.getByRole("button", { name: /Approve the plan/ });
    expect(approve).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /I have checked the points above/ }));
    await userEvent.click(approve);
    expect(calls.posts.at(-1)).toEqual({ path: "/generator/projects/g1/plan/approve", body: { base_version: 3, acknowledged: true } });
  });

  it("re-audit S16: a negative review with no listed issue is still shown and confirmed", async () => {
    calls.responses["/generator/projects/g1"] = project({ plan_review: { approved: false, issues: [] } });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText(/independent review did not approve this plan/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Approve the plan/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /I have checked the points above/ }));
    expect(screen.getByRole("button", { name: /Approve the plan/ })).toBeEnabled();
  });

  it("RG19: the editor covers the primary question and hypotheses, and saves on the version it opened", async () => {
    const hypotheses = { ...PLAN, questions_kind: "HYPOTHESES", primary_question: "What drives completion?", research_questions: ["H01: Distance is not associated with completion."], alternative_hypotheses: ["HA1: Distance is associated with completion."] } as ProposalPlan;
    calls.responses["/generator/projects/g1"] = project({ plan: hypotheses });
    calls.responses["PUT /generator/projects/g1/plan"] = project({ plan: hypotheses, plan_version: 4 });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    await userEvent.click(await screen.findByRole("button", { name: /Edit/ }));
    const primary = screen.getByLabelText("Primary research question");
    await userEvent.clear(primary);
    await userEvent.type(primary, "What determines completion?");
    const alternatives = screen.getByLabelText(/Alternative hypotheses/);
    await userEvent.clear(alternatives);
    await userEvent.type(alternatives, "HA1: Distance lowers completion.");
    await userEvent.click(screen.getByRole("button", { name: "Save the plan" }));
    const body = calls.puts[0]!.body as { plan: ProposalPlan; base_version: number };
    expect(body.base_version).toBe(3);
    expect(body.plan.primary_question).toBe("What determines completion?");
    expect(body.plan.research_questions).toEqual(["H01: Distance is not associated with completion."]); // nulls kept apart
    expect(body.plan.alternative_hypotheses).toEqual(["HA1: Distance lowers completion."]);
  });

  it("RG19/RG16: a calculation shown always matches the figures shown, with design effect and non-response", async () => {
    calls.responses["/generator/projects/g1"] = project();
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("Sample size: 343")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/Design effect/), "2");
    expect(screen.queryByText("Sample size: 343")).toBeNull(); // the old result is not shown for new figures
    expect(screen.getByLabelText("Where these come from")).toBeInTheDocument();
  });

  it("RG03: a new version saved beside an edited chapter is linked, never silently replacing it", async () => {
    calls.responses["/generator/projects/g1"] = project({
      plan_status: "approved",
      jobs: [{ id: "j2", kind: "chapter", chapter: 1, request: "", status: "succeeded", stage: "", error: null, warnings: [], result: { document_id: "d9", chapter: 1, separate_copy: true }, created_at: "", finished_at: "" }],
    });
    wrap(<GeneratorProjectPage />, "/generator/g1", "/generator/:id");
    expect(await screen.findByText("Saved as a separate document")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the new version" })).toHaveAttribute("href", "/documents/d9");
    // RG24: progress and outcomes are announced in a polite live region.
    expect(screen.getAllByRole("status").some((el) => el.getAttribute("aria-live") === "polite" && el.textContent?.includes("separate document"))).toBe(true);
  });
});

describe("assistant", () => {
  const CONVERSATION = { id: "c1", title: "Distance and completion", updated_at: new Date().toISOString() };

  it("links each citation to the library paper and drops markers it was not given", async () => {
    calls.responses["/assistant/conversations"] = [CONVERSATION];
    calls.responses["/assistant/conversations/c1"] = {
      ...CONVERSATION,
      messages: [
        { id: "m1", role: "user", content: "Does distance matter?", citations: [], created_at: "" },
        { id: "m2", role: "assistant", content: "Distance lowered completion [E1]. Unknown [E7].", citations: [{ marker: "E1", paper_id: "p1", title: "Distance and completion", year: 2023 }], created_at: "" },
      ],
    };
    wrap(<AssistantPage />, "/assistant/c1", "/assistant/:id");
    expect(await screen.findByText("Does distance matter?")).toBeInTheDocument();
    const marker = screen.getByRole("link", { name: "Source 1: Distance and completion" }); // RG24
    expect(marker).toHaveAttribute("href", "/papers/p1");
    expect(screen.getByText(/Distance lowered completion/).textContent).not.toContain("E7");
    expect(screen.getAllByRole("link", { name: "Distance and completion" }).some((l) => l.getAttribute("href") === "/papers/p1")).toBe(true);
  });

  it("sends a message, and shows why when AI is not available instead of a stand-in reply", async () => {
    calls.responses["/assistant/conversations/c1"] = { ...CONVERSATION, messages: [] };
    calls.postError = new ApiError(503, "AI_NOT_CONFIGURED", "The AI assistant is not configured.");
    wrap(<AssistantPage />, "/assistant/c1", "/assistant/:id");
    await userEvent.type(await screen.findByLabelText("Your message"), "How should I sample?{Enter}");
    expect(calls.posts.at(-1)).toEqual({ path: "/assistant/conversations/c1/messages", body: { content: "How should I sample?", client_id: expect.any(String) } });
    expect(await screen.findByText("AI features are not switched on yet")).toBeInTheDocument();
  });

  it("keeps the input closed while AI is not connected", async () => {
    calls.responses["/assistant/status"] = { ai: false, enabled: false };
    wrap(<AssistantPage />, "/assistant", "/assistant");
    expect(await screen.findByText("PaperAid AI is switched off for now")).toBeInTheDocument();
    expect(screen.getByLabelText("Your message")).toBeDisabled();
  });

  it("RG24: Enter while an input method is composing never sends", async () => {
    calls.responses["/assistant/conversations/c1"] = { ...CONVERSATION, messages: [] };
    wrap(<AssistantPage />, "/assistant/c1", "/assistant/:id");
    const input = await screen.findByLabelText("Your message");
    await userEvent.type(input, "你好");
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(calls.posts).toEqual([]);
  });

  it("RG18: a failed first message keeps its new conversation, and sending it again reuses its client id", async () => {
    calls.responses["POST /assistant/conversations"] = { id: "c9", title: "New conversation", updated_at: "" };
    calls.responses["/assistant/conversations/c9"] = { id: "c9", title: "New conversation", updated_at: "", messages: [] };
    calls.postError = new ApiError(502, "UPSTREAM_ERROR", "The AI provider is having problems.");
    wrap(<AssistantPage />, "/assistant", "/assistant/:id?");
    await userEvent.type(await screen.findByLabelText("Your message"), "How big should my sample be?{Enter}");
    await screen.findByText(/having problems/);
    calls.postError = null;
    await userEvent.type(screen.getByLabelText("Your message"), "{Enter}");
    const created = calls.posts.filter((c) => c.path === "/assistant/conversations");
    const sent = calls.posts.filter((c) => c.path.endsWith("/messages")).map((c) => c.body as { client_id: string });
    expect(created).toHaveLength(1); // one conversation, not one per attempt
    expect(sent).toHaveLength(2);
    expect(sent[0]!.client_id).toBe(sent[1]!.client_id);
  });

  it("PA07: the guides call the paper Q&A by its sidebar name", async () => {
    const { GUIDES } = await import("@/lib/guides");
    expect(Object.values(GUIDES).some((g) => g.title === "Research assistant")).toBe(false);
    expect(Object.values(GUIDES).some((g) => g.title === "Ask my papers")).toBe(true);
  });

  it("PA01: leaving the page never hands React the browser's scroll promise as an effect cleanup", async () => {
    // Some Chrome builds return a Promise from scrollIntoView; returning it from an effect crashed the whole workspace.
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void;
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      calls.responses["/assistant/conversations/c1"] = {
        ...CONVERSATION,
        messages: [{ id: "m1", role: "user", content: "Hello", citations: [], created_at: "" }],
      };
      const view = wrap(<AssistantPage />, "/assistant/c1", "/assistant/:id");
      expect(await screen.findByText("Hello")).toBeInTheDocument();
      view.unmount();
      const effectReturns = errors.mock.calls.filter((args) => String(args[0]).includes("must not return anything besides a function"));
      expect(effectReturns).toEqual([]);
    } finally {
      Element.prototype.scrollIntoView = original;
      errors.mockRestore();
    }
  });

  it("labels the assistant's replies as AI-generated", async () => {
    calls.responses["/assistant/conversations/c1"] = {
      ...CONVERSATION,
      messages: [{ id: "m2", role: "assistant", content: "Use stratified sampling.", citations: [], model: "deepseek-flash", created_at: "" }],
    };
    wrap(<AssistantPage />, "/assistant/c1", "/assistant/:id");
    expect(await screen.findByText(/AI-generated/)).toBeInTheDocument();
  });
});
