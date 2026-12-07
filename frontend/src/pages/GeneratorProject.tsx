import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Calculator, CheckCircle2, FileText, Loader2, PenLine, Trash2, Wand2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { AIError } from "@/components/GroundedAnswerView";
import { Container } from "@/components/Layout";
import { Alert, Badge, Button, Card, Input, Label, PageHeader, Select, Spinner, Textarea } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import {
  LEVEL_LABELS,
  SAMPLE_METHODS,
  type ChapterState,
  type GenerationJob,
  type GeneratorStatus,
  type ProposalPlan,
  type ResearchProject,
  type SampleMethod,
  type SampleSize,
} from "@/lib/generator";

const POLL_MS = 4000;

function jobLabel(job: GenerationJob): string {
  if (job.kind === "plan") return "the plan";
  if (job.kind === "revise") return `changes to Chapter ${job.chapter}`;
  return `Chapter ${job.chapter}`;
}

const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

/** One proposal: generate and approve the plan, calculate the sample size, then write and revise each chapter. */
export default function GeneratorProjectPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["generator-status"], queryFn: () => api.get<GeneratorStatus>("/generator/status") });
  const project = useQuery({
    queryKey: ["generator-project", id],
    queryFn: () => api.get<ResearchProject>(`/generator/projects/${id}`),
    refetchInterval: (query) => (query.state.data?.active_job ? POLL_MS : false),
  });
  // When a step finishes, the documents it wrote appear in Documents and on the dashboard (audit RG19).
  const wasActive = useRef(false);
  const activeNow = Boolean(project.data?.active_job);
  useEffect(() => {
    if (wasActive.current && !activeNow) {
      for (const key of ["documents", "document", "progress", "generator-projects"]) void queryClient.invalidateQueries({ queryKey: [key] });
    }
    wasActive.current = activeNow;
  }, [activeNow, queryClient]);
  const setProject = (p: ResearchProject) => {
    queryClient.setQueryData(["generator-project", id], p);
    void queryClient.invalidateQueries({ queryKey: ["generator-projects"] });
  };

  const start = useMutation({
    mutationFn: (body: { kind: GenerationJob["kind"]; chapter?: number; request?: string }) => api.post<GenerationJob>(`/generator/projects/${id}/jobs`, body),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["generator-project", id] }),
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/generator/projects/${id}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["generator-projects"] });
      navigate("/generator");
    },
  });

  if (project.isLoading) return <Container><Spinner /></Container>;
  if (project.error || !project.data)
    return (
      <Container>
        <Alert kind="error">{errorMessage(project.error)}</Alert>
        <Link className="mt-3 inline-block text-sm underline" to="/generator">Back to your proposals</Link>
      </Container>
    );

  const p = project.data;
  const busy = Boolean(p.active_job) || start.isPending;
  const aiReady = status.data?.ai ?? false;
  const last = p.jobs.find((j) => j.status === "failed" || j.status === "succeeded");

  return (
    <Container>
      <Link to="/generator" className="mb-3 inline-flex items-center gap-1 text-sm text-slate-600 hover:text-slate-900"><ArrowLeft className="h-4 w-4" /> Your proposals</Link>
      <PageHeader
        title={p.title}
        subtitle={
          <span className="flex flex-wrap items-center gap-2">
            <Badge>{LEVEL_LABELS[p.level]}</Badge>
            <span>Research proposal, Chapters One to Three, following {p.guide_label}</span>
          </span>
        }
        actions={
          <Button variant="ghost" size="sm" loading={remove.isPending} onClick={() => { if (window.confirm("Delete this proposal? Its plan and steps are removed; chapters already saved stay in Documents.")) remove.mutate(); }}>
            <Trash2 className="h-4 w-4" /> Delete
          </Button>
        }
      />
      <div className="space-y-4">
        {status.data && !aiReady && (
          <Alert kind="info" title={status.data.enabled ? "AI is not available for your account yet" : "Writing is switched off for now"}>
            The plan and the chapters are written once it is switched on. The sample-size calculator works now.
          </Alert>
        )}
        {p.citation_note && <p className="text-xs text-slate-500">{p.citation_note}</p>}
        {/* Announced to screen readers as the step moves on and when it ends (audit RG24). */}
        <div role="status" aria-live="polite" className="space-y-4">
          {p.active_job && (
            <Alert kind="info" title={`PaperAid is working on ${jobLabel(p.active_job)}`}>
              <span className="inline-flex items-center gap-2"><Loader2 className="h-4 w-4 animate-spin" aria-hidden />{p.active_job.stage || "Waiting to start"}. This can take several minutes; you can leave this page.</span>
            </Alert>
          )}
          {!p.active_job && last?.status === "failed" && <Alert kind="error" title={`Writing ${jobLabel(last)} did not finish`}>{last.error ?? "Please try again."}</Alert>}
          {!p.active_job && last?.status === "succeeded" && last.result?.separate_copy && last.result.document_id && (
            <Alert kind="warning" title="Saved as a separate document">
              You had edited this chapter, so the new version was not written over it.{" "}
              <Link className="font-medium underline" to={`/documents/${last.result.document_id}`}>Open the new version</Link> and compare.
            </Alert>
          )}
          {!p.active_job && last?.status === "succeeded" && last.warnings.length > 0 && (
            <Alert kind="warning" title={`Check these in ${jobLabel(last)}`}>
              <ul className="list-disc pl-5">{last.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
            </Alert>
          )}
        </div>
        {start.error && <AIError error={start.error} />}

        <PlanSection project={p} busy={busy} aiReady={aiReady} onStart={() => start.mutate({ kind: "plan" })} onSaved={setProject} />
        <SampleSection project={p} busy={busy} onSaved={setProject} />
        <Card className="p-5">
          <h2 className="mb-1 font-semibold text-slate-950">3. Chapters</h2>
          <p className="mb-4 text-sm text-slate-600">Each chapter is written from the approved plan and saved as a document you can edit, cite in and export. Objectives and questions are placed exactly as approved.</p>
          {p.plan_status !== "approved" && <p className="mb-3 text-sm text-slate-500">Approve the plan to write the chapters.</p>}
          <div className="space-y-3">
            {p.chapters.map((c) => (
              <ChapterRow key={c.number} chapter={c} approved={p.plan_status === "approved"} busy={busy} aiReady={aiReady}
                onWrite={() => start.mutate({ kind: "chapter", chapter: c.number })}
                onRevise={(request) => start.mutate({ kind: "revise", chapter: c.number, request })} />
            ))}
          </div>
        </Card>
      </div>
    </Container>
  );
}

// ------------------------------------------------------------------------------------------------------- plan
function PlanSection({ project, busy, aiReady, onStart, onSaved }: { project: ResearchProject; busy: boolean; aiReady: boolean; onStart: () => void; onSaved: (p: ResearchProject) => void }) {
  const [editing, setEditing] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const plan = project.plan;
  const negative = project.plan_review.approved === false;
  const raised = (project.plan_review.issues ?? []).length > 0 || !negative
    ? project.plan_review.issues ?? []
    : ["PaperAid's independent review did not approve this plan. Read it carefully before you approve it."];
  const assumed = plan?.sampling_assumed ?? [];
  const mustConfirm = negative || raised.length > 0 || assumed.length > 0; // re-audit S16
  useEffect(() => {
    setAcknowledged(false);
  }, [project.plan_version]);
  const approve = useMutation({
    mutationFn: () => api.post<ResearchProject>(`/generator/projects/${project.id}/plan/approve`, { base_version: project.plan_version, acknowledged }),
    onSuccess: onSaved,
  });
  const closeEditor = (p?: ResearchProject) => {
    if (p) onSaved(p);
    setEditing(false);
    requestAnimationFrame(() => heading.current?.focus()); // focus returns to the plan (RG24)
  };

  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 ref={heading} tabIndex={-1} className="font-semibold text-slate-950 outline-none">1. The plan</h2>
          <p className="text-sm text-slate-600">Title, problem, objectives, questions, design and sampling. Nothing is written until you approve it.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {plan && !editing && <Button variant="secondary" size="sm" onClick={() => setEditing(true)} disabled={busy}><PenLine className="h-4 w-4" /> Edit</Button>}
          <Button variant={plan ? "secondary" : "accent"} size="sm" onClick={onStart} disabled={busy || !aiReady}>
            <Wand2 className="h-4 w-4" /> {plan ? "Generate a new plan" : "Generate the plan"}
          </Button>
        </div>
      </div>
      {!plan && <p className="text-sm text-slate-500">No plan yet.</p>}
      {plan && editing && <PlanEditor project={project} plan={plan} busy={busy} onDone={closeEditor} />}
      {plan && !editing && (
        <>
          <PlanView plan={plan} />
          {project.problems.length > 0 && (
            <div className="mt-4"><Alert kind="warning" title="Fix before approving"><ul className="list-disc pl-5">{project.problems.map((x) => <li key={x}>{x}</li>)}</ul></Alert></div>
          )}
          {project.advice.length > 0 && (
            <div className="mt-3"><Alert kind="info" title="Advice from the guide"><ul className="list-disc pl-5">{project.advice.map((x) => <li key={x}>{x}</li>)}</ul></Alert></div>
          )}
          {raised.length > 0 && (
            <div className="mt-3"><Alert kind="warning" title="What the review raised"><ul className="list-disc pl-5">{raised.map((x) => <li key={x}>{x}</li>)}</ul></Alert></div>
          )}
          {assumed.length > 0 && (
            <div className="mt-3">
              <Alert kind="info" title="Settings PaperAid assumed for the sample size">
                <ul className="list-disc pl-5">{assumed.map((x) => <li key={x}>{x}</li>)}</ul>
                Change them in the sample-size calculator if your study needs others.
              </Alert>
            </div>
          )}
          {plan.questions_for_student.length > 0 && (
            <div className="mt-3"><Alert kind="info" title="Questions for you"><ul className="list-disc pl-5">{plan.questions_for_student.map((x) => <li key={x}>{x}</li>)}</ul></Alert></div>
          )}
          <div className="mt-4 flex flex-wrap items-center gap-3">
            {project.plan_status === "approved" ? (
              <span className="inline-flex items-center gap-1 text-sm font-medium text-green-700"><CheckCircle2 className="h-4 w-4" /> Approved</span>
            ) : (
              <>
                {mustConfirm && (
                  <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)} />
                    I have checked the points above
                  </label>
                )}
                <Button onClick={() => approve.mutate()} loading={approve.isPending} disabled={busy || project.problems.length > 0 || (mustConfirm && !acknowledged)}>
                  <CheckCircle2 className="h-4 w-4" /> Approve the plan
                </Button>
              </>
            )}
            {approve.error && <span className="text-sm text-red-700">{errorMessage(approve.error)}</span>}
          </div>
        </>
      )}
    </Card>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className="mt-0.5 whitespace-pre-wrap text-sm text-slate-800">{children}</dd>
    </div>
  );
}

function PlanView({ plan }: { plan: ProposalPlan }) {
  const questionsLabel = { QUESTIONS: "Research questions", HYPOTHESES: "Hypotheses", PROPOSITIONS: "Propositions" }[plan.questions_kind];
  return (
    <dl className="grid gap-4 sm:grid-cols-2">
      <div className="sm:col-span-2"><Field label="Title">{plan.title}</Field></div>
      <div className="sm:col-span-2"><Field label="Problem">{plan.problem}</Field></div>
      <div className="sm:col-span-2"><Field label="Purpose">{plan.purpose}</Field></div>
      <Field label="Specific objectives"><ol className="list-decimal pl-5">{plan.specific_objectives.map((o) => <li key={o}>{o}</li>)}</ol></Field>
      <Field label={questionsLabel}>
        {plan.primary_question && <p className="mb-1 font-medium">{plan.primary_question}</p>}
        <ol className="list-decimal pl-5">{plan.research_questions.map((q) => <li key={q}>{q}</li>)}</ol>
        {plan.questions_kind === "HYPOTHESES" && plan.alternative_hypotheses.length > 0 && (
          <>
            <p className="mt-1 text-xs text-slate-500">Alternative hypotheses</p>
            <ol className="list-decimal pl-5">{plan.alternative_hypotheses.map((q) => <li key={q}>{q}</li>)}</ol>
          </>
        )}
      </Field>
      <Field label="Design">{plan.design}</Field>
      <Field label="Study area and population">{[plan.study_area, plan.population].filter(Boolean).join("; ")}</Field>
      <Field label="Sampling">{plan.sampling}</Field>
      <Field label="Inclusion">{plan.inclusion}</Field>
      <Field label="Theory">{plan.theory}</Field>
      <Field label="Scope">{plan.scope}</Field>
      {plan.research_gap.missing && <div className="sm:col-span-2"><Field label="Research gap">{plan.research_gap.missing}</Field></div>}
    </dl>
  );
}

function PlanEditor({ project, plan, busy, onDone }: { project: ResearchProject; plan: ProposalPlan; busy: boolean; onDone: (p?: ResearchProject) => void }) {
  const hypotheses = plan.questions_kind === "HYPOTHESES";
  // The version this form was opened on: a save after someone else's change is refused, never merged (RG19).
  const [baseVersion] = useState(project.plan_version);
  const [alignment, setAlignment] = useState(plan.alignment);
  const [draft, setDraft] = useState({
    title: plan.title,
    problem: plan.problem,
    purpose: plan.purpose,
    primary_question: plan.primary_question,
    objectives: plan.specific_objectives.join("\n"),
    questions: plan.research_questions.join("\n"),
    alternatives: plan.alternative_hypotheses.join("\n"),
    design: plan.design,
    study_area: plan.study_area,
    population: plan.population,
    sampling: plan.sampling,
    inclusion: plan.inclusion,
    theory: plan.theory,
    scope: plan.scope,
  });
  const set = (key: keyof typeof draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [key]: e.target.value });
  const save = useMutation({
    mutationFn: () => {
      const next: ProposalPlan = {
        ...plan,
        title: draft.title.trim(),
        problem: draft.problem.trim(),
        purpose: draft.purpose.trim(),
        primary_question: draft.primary_question.trim(),
        specific_objectives: lines(draft.objectives),
        research_questions: lines(draft.questions),
        alternative_hypotheses: hypotheses ? lines(draft.alternatives) : plan.alternative_hypotheses,
        alignment,
        design: draft.design.trim(),
        study_area: draft.study_area.trim(),
        population: draft.population.trim(),
        sampling: draft.sampling.trim(),
        inclusion: draft.inclusion.trim(),
        theory: draft.theory.trim(),
        scope: draft.scope.trim(),
      };
      return api.put<ResearchProject>(`/generator/projects/${project.id}/plan`, { plan: next, base_version: baseVersion });
    },
    onSuccess: (p) => onDone(p),
  });

  const text = (key: keyof typeof draft, label: string, rows = 3) => (
    <div>
      <Label htmlFor={`plan-${key}`}>{label}</Label>
      <Textarea id={`plan-${key}`} rows={rows} value={draft[key]} onChange={set(key)} />
    </div>
  );
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      {project.plan_status === "approved" && <Alert kind="warning">Saving changes returns the plan to draft. Chapters already written show which sections need review.</Alert>}
      <div><Label htmlFor="plan-title">Title</Label><Input id="plan-title" value={draft.title} onChange={set("title")} /></div>
      {text("problem", "Problem", 5)}
      {text("purpose", "Purpose", 2)}
      {text("primary_question", "Primary research question", 2)}
      {text("objectives", "Specific objectives (one per line)", 4)}
      {text("questions", hypotheses ? "Null hypotheses, and any descriptive questions (one per line)" : "Research questions (one per line)", 4)}
      {hypotheses && text("alternatives", "Alternative hypotheses, one for each null hypothesis, in the same order", 4)}
      {alignment.length > 0 && (
        <fieldset className="space-y-2 rounded-lg border border-slate-200 p-3">
          <legend className="px-1 text-sm font-medium text-slate-800">How each objective will be answered</legend>
          {alignment.map((row, index) => (
            <div key={index} className="grid gap-2 sm:grid-cols-3">
              {(["data", "collection", "analysis"] as const).map((key) => (
                <div key={key}>
                  <Label htmlFor={`align-${index}-${key}`}>Objective {row.objective}: {key === "data" ? "data needed" : key}</Label>
                  <Input id={`align-${index}-${key}`} value={row[key]} maxLength={key === "analysis" ? 1000 : 800}
                    onChange={(e) => setAlignment(alignment.map((r, i) => (i === index ? { ...r, [key]: e.target.value } : r)))} />
                </div>
              ))}
            </div>
          ))}
        </fieldset>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        {text("design", "Design", 2)}
        {text("sampling", "Sampling", 2)}
        {text("study_area", "Study area", 2)}
        {text("population", "Population", 2)}
        {text("inclusion", "Inclusion and exclusion", 2)}
        {text("theory", "Theory", 2)}
      </div>
      {text("scope", "Scope", 3)}
      {save.error && <Alert kind="error">{errorMessage(save.error)}</Alert>}
      <div className="flex gap-2">
        <Button type="submit" loading={save.isPending} disabled={busy}>Save the plan</Button>
        <Button type="button" variant="ghost" onClick={() => onDone()}>Cancel</Button>
      </div>
    </form>
  );
}

// ------------------------------------------------------------------------------------------------ sample size
const DEFAULT_SAMPLE: SampleSize = {
  method: "YAMANE", population: null, population_source: "", margin: 0.05, confidence: 95, proportion: 0.5, stated: null, rationale: "",
  design_effect: null, nonresponse_rate: null, adjustment_source: "",
};
const NEEDS_POPULATION: SampleMethod[] = ["YAMANE", "KREJCIE_MORGAN", "CENSUS"];

function SampleSection({ project, busy, onSaved }: { project: ResearchProject; busy: boolean; onSaved: (p: ResearchProject) => void }) {
  const initial = (): SampleSize =>
    project.plan?.sample_size ?? { ...DEFAULT_SAMPLE, population: project.inputs.population_size, population_source: project.inputs.population_source };
  const [sample, setSample] = useState<SampleSize>(initial);
  const planVersion = project.plan_version;
  useEffect(() => {
    setSample(initial());
  }, [planVersion]);
  const num = (value: string) => (value === "" ? null : Number(value));

  const calc = useMutation({ mutationFn: () => api.post<{ size: number | null; steps: string; missing: string }>(`/generator/projects/${project.id}/sample-size`, { sample_size: sample }) });
  const set = <K extends keyof SampleSize>(key: K, value: SampleSize[K]) => {
    setSample({ ...sample, [key]: value });
    calc.reset(); // a result shown is always the result of the figures shown (RG19)
  };
  const edited = JSON.stringify(sample) !== JSON.stringify(initial());
  const save = useMutation({
    mutationFn: () => api.put<ResearchProject>(`/generator/projects/${project.id}/plan`, { plan: { ...project.plan!, sample_size: sample }, base_version: project.plan_version }),
    onSuccess: onSaved,
  });
  const result = calc.data ?? (project.plan && !edited ? project.sample : null);
  const adjusted = sample.design_effect !== null || sample.nonresponse_rate !== null;

  return (
    <Card className="p-5">
      <h2 className="mb-1 flex items-center gap-2 font-semibold text-slate-950"><Calculator className="h-4 w-4" /> 2. Sample size</h2>
      <p className="mb-4 text-sm text-slate-600">Calculated by code from your own figures; PaperAid never supplies a population size.</p>
      <div className="grid gap-3 sm:grid-cols-3">
        <div>
          <Label htmlFor="s-method">Method</Label>
          <Select id="s-method" value={sample.method} onChange={(e) => set("method", e.target.value as SampleMethod)}>
            {SAMPLE_METHODS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
          </Select>
        </div>
        {(NEEDS_POPULATION.includes(sample.method) || sample.method === "COCHRAN") && (
          <div>
            <Label htmlFor="s-pop">Population size (N){sample.method === "COCHRAN" ? ", optional" : ""}</Label>
            <Input id="s-pop" type="number" min={1} value={sample.population ?? ""} onChange={(e) => set("population", num(e.target.value))} />
          </div>
        )}
        {sample.population !== null && (
          <div>
            <Label htmlFor="s-src">Source of N</Label>
            <Input id="s-src" value={sample.population_source} maxLength={300} onChange={(e) => set("population_source", e.target.value)} />
          </div>
        )}
        {(sample.method === "YAMANE" || sample.method === "COCHRAN") && (
          <div>
            <Label htmlFor="s-margin">Margin of error</Label>
            <Select id="s-margin" value={String(sample.margin)} onChange={(e) => set("margin", Number(e.target.value))}>
              {[0.01, 0.03, 0.05, 0.08, 0.1].map((m) => <option key={m} value={m}>{Math.round(m * 100)}%</option>)}
            </Select>
          </div>
        )}
        {sample.method === "COCHRAN" && (
          <>
            <div>
              <Label htmlFor="s-conf">Confidence</Label>
              <Select id="s-conf" value={sample.confidence} onChange={(e) => set("confidence", Number(e.target.value) as SampleSize["confidence"])}>
                {[90, 95, 99].map((c) => <option key={c} value={c}>{c}%</option>)}
              </Select>
            </div>
            <div>
              <Label htmlFor="s-prop">Expected proportion</Label>
              <Input id="s-prop" type="number" step="0.01" min={0.01} max={0.99} value={sample.proportion} onChange={(e) => set("proportion", Number(e.target.value))} />
            </div>
          </>
        )}
        {(sample.method === "AUTHOR_STATED" || sample.method === "SATURATION") && (
          <div>
            <Label htmlFor="s-stated">Number of participants</Label>
            <Input id="s-stated" type="number" min={1} value={sample.stated ?? ""} onChange={(e) => set("stated", num(e.target.value))} />
          </div>
        )}
      </div>
      {sample.method !== "NOT_APPLICABLE" && sample.method !== "SATURATION" && (
        <div className="mt-3 grid gap-3 sm:grid-cols-3">
          <div>
            <Label htmlFor="s-deff">Design effect (optional)</Label>
            <Input id="s-deff" type="number" step="0.1" min={1} max={100} value={sample.design_effect ?? ""} onChange={(e) => set("design_effect", num(e.target.value))} />
          </div>
          <div>
            <Label htmlFor="s-nr">Expected non-response (optional, e.g. 0.1)</Label>
            <Input id="s-nr" type="number" step="0.01" min={0} max={0.9} value={sample.nonresponse_rate ?? ""} onChange={(e) => set("nonresponse_rate", num(e.target.value))} />
          </div>
          {adjusted && (
            <div>
              <Label htmlFor="s-adj">Where these come from</Label>
              <Input id="s-adj" value={sample.adjustment_source} maxLength={300} onChange={(e) => set("adjustment_source", e.target.value)} />
            </div>
          )}
        </div>
      )}
      {(sample.method === "AUTHOR_STATED" || sample.method === "SATURATION") && (
        <div className="mt-3">
          <Label htmlFor="s-why">Why that number</Label>
          <Textarea id="s-why" rows={2} maxLength={600} value={sample.rationale} onChange={(e) => set("rationale", e.target.value)} />
        </div>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button variant="secondary" onClick={() => calc.mutate()} loading={calc.isPending}><Calculator className="h-4 w-4" /> Calculate</Button>
        {project.plan && <Button variant="secondary" onClick={() => save.mutate()} loading={save.isPending} disabled={busy}>Use in the plan</Button>}
      </div>
      {(calc.error || save.error) && <div className="mt-3"><Alert kind="error">{errorMessage(calc.error ?? save.error)}</Alert></div>}
      {result && (
        <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
          {result.size !== null && <p className="font-semibold text-slate-900">Sample size: {result.size}</p>}
          {result.missing && <p className="text-amber-800">{result.missing}</p>}
          {result.steps && <pre className="mt-2 whitespace-pre-wrap font-sans text-slate-700">{result.steps}</pre>}
        </div>
      )}
    </Card>
  );
}

// --------------------------------------------------------------------------------------------------- chapters
function ChapterRow({ chapter, approved, busy, aiReady, onWrite, onRevise }: { chapter: ChapterState; approved: boolean; busy: boolean; aiReady: boolean; onWrite: () => void; onRevise: (request: string) => void }) {
  const [request, setRequest] = useState("");
  const [asking, setAsking] = useState(false);
  const canWrite = approved && !busy && aiReady && chapter.blockers.length === 0;
  return (
    <div className="rounded-lg border border-slate-200 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="font-medium text-slate-900">Chapter {chapter.number}: {chapter.title}</p>
          <p className="text-xs text-slate-500">{chapter.written ? "Written" : "Not written yet"}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {chapter.document_id && (
            <Link to={`/documents/${chapter.document_id}`} className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50">
              <FileText className="h-4 w-4" /> Open in the editor
            </Link>
          )}
          {chapter.written && <Button variant="secondary" size="sm" disabled={!canWrite} onClick={() => setAsking(!asking)}>Ask for changes</Button>}
          <Button variant={chapter.written ? "ghost" : "primary"} size="sm" disabled={!canWrite} onClick={() => { if (!chapter.written || window.confirm("Write this chapter again? The new version replaces the current one in its document, and the earlier version stays in its history. If you have edited the chapter, the new version is saved as a separate document instead.")) onWrite(); }}>
            <Wand2 className="h-4 w-4" /> {chapter.written ? "Write again" : "Write"}
          </Button>
        </div>
      </div>
      {chapter.blockers.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-sm text-amber-800">{chapter.blockers.map((b) => <li key={b}>{b}</li>)}</ul>
      )}
      {chapter.needs_review.length > 0 && (
        <div className="mt-2 text-sm text-amber-800">
          The plan changed after these sections were written; review them or ask for changes:
          <ul className="list-disc pl-5">{chapter.needs_review.map((s) => <li key={s}>{s}</li>)}</ul>
        </div>
      )}
      {asking && (
        <form className="mt-3 space-y-2" onSubmit={(e) => { e.preventDefault(); if (request.trim().length >= 5) { onRevise(request.trim()); setRequest(""); setAsking(false); } }}>
          <Label htmlFor={`rev-${chapter.number}`}>What should change? Name the section if it is only one.</Label>
          <Textarea id={`rev-${chapter.number}`} rows={3} maxLength={4000} value={request} onChange={(e) => setRequest(e.target.value)} placeholder="e.g. In 1.2 Problem Statement, make the gap specific to the study area." />
          <Button type="submit" size="sm" disabled={request.trim().length < 5}>Send</Button>
        </form>
      )}
    </div>
  );
}
