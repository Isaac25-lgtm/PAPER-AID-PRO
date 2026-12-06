import { useMutation, useQuery } from "@tanstack/react-query";
import { FilePlus2, Wand2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";

import { Container } from "@/components/Layout";
import { Alert, Badge, Button, Card, EmptyState, Input, Label, PageHeader, Select, Spinner, Textarea } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { LEVEL_LABELS, STUDY_TYPES, SUBJECTS, type GeneratorStatus, type Level, type ProjectSummary, type ResearchProject, type StudyType, type Subject } from "@/lib/generator";

const STATUS_LABEL: Record<ProjectSummary["plan_status"], string> = { none: "No plan yet", draft: "Plan to review", approved: "Plan approved" };

/** The research proposal generator: a proposal (Chapters One to Three) drafted from an approved plan. */
export default function GeneratorPage() {
  const navigate = useNavigate();
  const status = useQuery({ queryKey: ["generator-status"], queryFn: () => api.get<GeneratorStatus>("/generator/status") });
  const projects = useQuery({ queryKey: ["generator-projects"], queryFn: () => api.get<ProjectSummary[]>("/generator/projects") });

  const [topic, setTopic] = useState("");
  const [level, setLevel] = useState<Level>("MASTERS");
  const [programme, setProgramme] = useState("");
  const [faculty, setFaculty] = useState("");
  const [studyArea, setStudyArea] = useState("");
  const [population, setPopulation] = useState("");
  const [studyType, setStudyType] = useState<StudyType | "">("");
  const [subject, setSubject] = useState<Subject>("all");
  const [populationSize, setPopulationSize] = useState("");
  const [populationSource, setPopulationSource] = useState("");
  const [four, setFour] = useState(false);
  const [notes, setNotes] = useState("");
  const [studentName, setStudentName] = useState("");
  const [regNumber, setRegNumber] = useState("");
  const [supervisor, setSupervisor] = useState("");
  const [institution, setInstitution] = useState("");
  const [submission, setSubmission] = useState("");

  const guideLevel = status.data?.guide.levels.find((l) => l.key === level);
  const create = useMutation({
    mutationFn: () =>
      api.post<ResearchProject>("/generator/projects", {
        inputs: {
          topic: topic.trim(),
          level,
          programme: programme.trim(),
          faculty: faculty.trim(),
          study_area: studyArea.trim(),
          population: population.trim(),
          study_type: studyType || null,
          subject,
          notes: notes.trim(),
          population_size: populationSize ? Number(populationSize) : null,
          population_source: populationSource.trim(),
          four_objectives: level !== "PHD" && four,
        },
        title_page: { student_name: studentName.trim(), reg_number: regNumber.trim(), supervisor: supervisor.trim(), institution: institution.trim(), submission_date: submission.trim() },
      }),
    onSuccess: (project) => navigate(`/generator/${project.id}`),
  });

  // A population figure is the student's own and needs its source (audit RG16).
  const sourceMissing = populationSize !== "" && !populationSource.trim();
  const ready = topic.trim().length >= 10 && !sourceMissing;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (ready) create.mutate();
  };
  const guideName = status.data?.guide.source || "your university's research guide";

  return (
    <Container>
      <PageHeader
        title="Proposal generator"
        subtitle={`PaperAid drafts a research proposal (Chapters One to Three) for a Bachelor's, Postgraduate Diploma, Master's or PhD study, following ${guideName}. You review and approve the plan before anything is written, and every citation comes from a source PaperAid has read.`}
      />
      {status.data && !status.data.ai && (
        <div className="mb-4">
          <Alert kind="info" title={status.data.enabled ? "AI is not available for your account yet" : "Writing is switched off for now"}>
            You can set up a proposal and use the sample-size calculator now. Generating the plan and the chapters starts once it is switched on.
          </Alert>
        </div>
      )}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <Card className="p-5">
          <h2 className="mb-3 flex items-center gap-2 font-semibold text-slate-950"><FilePlus2 className="h-4 w-4" /> Start a proposal</h2>
          <form className="space-y-4" onSubmit={submit}>
            <div>
              <Label htmlFor="g-topic">Topic</Label>
              <Textarea id="g-topic" rows={2} value={topic} maxLength={300} onChange={(e) => setTopic(e.target.value)} placeholder="e.g. Mobile money use and the growth of small retail businesses in Gulu City" />
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <Label htmlFor="g-level">Level</Label>
                <Select id="g-level" value={level} onChange={(e) => setLevel(e.target.value as Level)}>
                  {(status.data?.guide.levels ?? []).map((l) => <option key={l.key} value={l.key}>{l.label}</option>)}
                  {!status.data && Object.entries(LEVEL_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </Select>
                {guideLevel && (
                  <p className="mt-1 text-xs text-slate-500">
                    {guideLevel.pages[0]} to {guideLevel.pages[1]} pages;{" "}
                    {guideLevel.objectives[0] === guideLevel.objectives[1] ? guideLevel.objectives[0] : `${guideLevel.objectives[0]} to ${guideLevel.objectives[1]}`} specific objectives
                    {level !== "PHD" ? ` (${guideLevel.objectives_if_asked} if you ask)` : ""}.
                  </p>
                )}
              </div>
              <div>
                <Label htmlFor="g-type">Study type</Label>
                <Select id="g-type" value={studyType} onChange={(e) => setStudyType(e.target.value as StudyType | "")}>
                  <option value="">Not sure yet (PaperAid proposes one)</option>
                  {STUDY_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                </Select>
              </div>
              <div className="sm:col-span-2">
                <Label htmlFor="g-subject">Field</Label>
                <Select id="g-subject" value={subject} onChange={(e) => setSubject(e.target.value as Subject)}>
                  {SUBJECTS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
                </Select>
                <p className="mt-1 text-xs text-slate-500">Decides which scholarly databases PaperAid searches for evidence.</p>
              </div>
              <div>
                <Label htmlFor="g-programme">Programme</Label>
                <Input id="g-programme" value={programme} maxLength={150} onChange={(e) => setProgramme(e.target.value)} placeholder="e.g. Master of Business Administration" />
              </div>
              <div>
                <Label htmlFor="g-faculty">Faculty or school</Label>
                <Input id="g-faculty" value={faculty} maxLength={150} onChange={(e) => setFaculty(e.target.value)} />
              </div>
              <div>
                <Label htmlFor="g-area">Study area</Label>
                <Input id="g-area" value={studyArea} maxLength={200} onChange={(e) => setStudyArea(e.target.value)} placeholder="e.g. Gulu City" />
              </div>
              <div>
                <Label htmlFor="g-population">Study population</Label>
                <Input id="g-population" value={population} maxLength={200} onChange={(e) => setPopulation(e.target.value)} placeholder="e.g. Owners of registered small retail shops" />
              </div>
              <div>
                <Label htmlFor="g-size">Population size (your own figure, optional)</Label>
                <Input id="g-size" type="number" min={1} value={populationSize} onChange={(e) => setPopulationSize(e.target.value)} />
              </div>
              <div>
                <Label htmlFor="g-source">Where that figure comes from</Label>
                <Input id="g-source" value={populationSource} maxLength={300} onChange={(e) => setPopulationSource(e.target.value)} placeholder="e.g. City trade licence register, 2026" aria-invalid={sourceMissing || undefined} aria-describedby={sourceMissing ? "g-source-hint" : undefined} />
                {sourceMissing && <p id="g-source-hint" className="mt-1 text-xs text-rose-700">Say where your population figure comes from.</p>}
              </div>
            </div>
            {level !== "PHD" && (
              <label className="flex items-center gap-2 text-sm text-slate-700">
                <input type="checkbox" checked={four} onChange={(e) => setFour(e.target.checked)} /> I need four specific objectives instead of three
              </label>
            )}
            <div>
              <Label htmlFor="g-notes">Anything already decided (optional)</Label>
              <Textarea id="g-notes" rows={3} value={notes} maxLength={4000} onChange={(e) => setNotes(e.target.value)} placeholder="A concept summary, your supervisor's guidance, the design you were asked to use..." />
            </div>
            <details className="rounded-lg border border-slate-200 p-3">
              <summary className="cursor-pointer text-sm font-medium text-slate-800">Title page (printed only; never sent to the AI)</summary>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <div><Label htmlFor="g-name">Your name</Label><Input id="g-name" value={studentName} maxLength={120} onChange={(e) => setStudentName(e.target.value)} /></div>
                <div><Label htmlFor="g-reg">Registration number</Label><Input id="g-reg" value={regNumber} maxLength={60} onChange={(e) => setRegNumber(e.target.value)} /></div>
                <div><Label htmlFor="g-sup">Supervisor</Label><Input id="g-sup" value={supervisor} maxLength={160} onChange={(e) => setSupervisor(e.target.value)} /></div>
                <div><Label htmlFor="g-inst">Institution</Label><Input id="g-inst" value={institution} maxLength={160} onChange={(e) => setInstitution(e.target.value)} /></div>
                <div><Label htmlFor="g-date">Submission date</Label><Input id="g-date" value={submission} maxLength={40} onChange={(e) => setSubmission(e.target.value)} placeholder="e.g. March 2027" /></div>
              </div>
            </details>
            {create.error && <Alert kind="error">{errorMessage(create.error)}</Alert>}
            <Button type="submit" loading={create.isPending} disabled={!ready}>
              <Wand2 className="h-4 w-4" /> Create proposal
            </Button>
          </form>
        </Card>
        <div>
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Your proposals</h2>
          {projects.isLoading && <Spinner />}
          {projects.error && <Alert kind="error">{errorMessage(projects.error)}</Alert>}
          {projects.data?.length === 0 && <EmptyState title="No proposals yet">Start one with the form.</EmptyState>}
          <ul className="space-y-2">
            {projects.data?.map((p) => (
              <li key={p.id}>
                <Link to={`/generator/${p.id}`} className="block rounded-lg border border-slate-200 bg-white p-3 hover:border-slate-300">
                  <p className="line-clamp-2 text-sm font-medium text-slate-900">{p.title}</p>
                  <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <Badge>{LEVEL_LABELS[p.level]}</Badge>
                    <span>{STATUS_LABEL[p.plan_status]}</span>
                    <span>{relativeTime(p.updated_at)}</span>
                  </p>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Container>
  );
}
