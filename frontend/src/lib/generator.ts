// Types for the research proposal generator (/api/v1/generator) and the AI assistant (/api/v1/assistant).
// Mirrors backend/app/api/routes/generator.py and assistant.py.

import type { Subject } from "@/lib/types";

export type Level = "BACHELORS" | "PGD" | "MASTERS" | "PHD";
export type StudyType = "QUANTITATIVE" | "QUALITATIVE" | "MIXED" | "SECONDARY" | "NON_EMPIRICAL";
export type QuestionsKind = "QUESTIONS" | "HYPOTHESES" | "PROPOSITIONS";
export type SampleMethod = "YAMANE" | "COCHRAN" | "KREJCIE_MORGAN" | "CENSUS" | "SATURATION" | "AUTHOR_STATED" | "NOT_APPLICABLE";

export const STUDY_TYPES: { value: StudyType; label: string }[] = [
  { value: "QUANTITATIVE", label: "Quantitative" },
  { value: "QUALITATIVE", label: "Qualitative" },
  { value: "MIXED", label: "Mixed methods" },
  { value: "SECONDARY", label: "Secondary data" },
  { value: "NON_EMPIRICAL", label: "Non-empirical (desk or theoretical)" },
];

export const SAMPLE_METHODS: { value: SampleMethod; label: string }[] = [
  { value: "YAMANE", label: "Yamane (1967)" },
  { value: "COCHRAN", label: "Cochran (1977)" },
  { value: "KREJCIE_MORGAN", label: "Krejcie and Morgan (1970)" },
  { value: "CENSUS", label: "Census (everyone)" },
  { value: "SATURATION", label: "Saturation (qualitative)" },
  { value: "AUTHOR_STATED", label: "A number I state" },
  { value: "NOT_APPLICABLE", label: "Not applicable" },
];

export interface GuideLevel {
  key: Level;
  label: string;
  pages: [number, number];
  objectives: [number, number];
  objectives_if_asked: number;
}

export interface GeneratorStatus {
  ai: boolean;
  enabled: boolean;
  guide: {
    id: string;
    label: string;
    source: string;
    levels: GuideLevel[];
    words_per_page: number;
    citation_note?: string;
  };
}

// The broad field: which scholarly databases the evidence is searched in (audit RG17); the same list as search.
export type { Subject } from "@/lib/types";
export { SUBJECTS } from "@/lib/types";

export interface ProposalInputs {
  topic: string;
  level: Level;
  programme: string;
  faculty: string;
  study_area: string;
  population: string;
  study_type: StudyType | null;
  subject: Subject;
  notes: string;
  population_size: number | null;
  population_source: string;
  expected_participants: number | null;
  sample_rationale?: string;
  design_effect: number | null;
  nonresponse_rate: number | null;
  sampling_adjustment_source: string;
  four_objectives: boolean;
}

export interface TitlePage {
  student_name: string;
  reg_number: string;
  supervisor: string;
  submission_date: string;
  institution: string;
}

export interface SampleSize {
  method: SampleMethod;
  population: number | null;
  population_source: string;
  margin: number;
  confidence: 90 | 95 | 99;
  proportion: number;
  stated: number | null;
  rationale: string;
  design_effect: number | null;
  nonresponse_rate: number | null;
  adjustment_source: string;
}

export interface AlignmentRow {
  objective: number;
  data: string;
  collection: string;
  analysis: string;
}

export interface ProposalPlan {
  title: string;
  problem: string;
  purpose: string;
  specific_objectives: string[];
  questions_kind: QuestionsKind;
  research_questions: string[];
  primary_question: string;
  alternative_hypotheses: string[];
  study_type: StudyType;
  design: string;
  study_area: string;
  population: string;
  sampling: string;
  sample_size: SampleSize;
  inclusion: string;
  variables: { independent: string[]; dependent: string[]; intervening: string[] };
  alignment: AlignmentRow[];
  theory: string;
  scope: string;
  timeline_months: number;
  research_gap: { known: string; missing: string; contribution: string; evidence: string[] };
  gaps: string[];
  questions_for_student: string[];
  sampling_assumed: string[];
}

export interface GenerationJob {
  id: string;
  kind: "plan" | "chapter" | "revise";
  chapter: number | null;
  request: string;
  status: "queued" | "running" | "succeeded" | "failed";
  stage: string;
  error: string | null;
  warnings: string[];
  // What the step produced: the chapter's document, or a separate copy when the student had edited the chapter.
  result: { document_id?: string; chapter?: number; separate_copy?: boolean };
  created_at: string;
  finished_at: string | null;
}

export interface ChapterState {
  number: 1 | 2 | 3;
  title: string;
  document_id: string | null;
  written: boolean;
  blockers: string[];
  needs_review: string[];
}

export interface ProjectSummary {
  id: string;
  title: string;
  level: Level;
  plan_status: "none" | "draft" | "approved";
  updated_at: string;
}

export interface ResearchProject extends ProjectSummary {
  inputs: ProposalInputs;
  title_page: TitlePage;
  plan: ProposalPlan | null;
  plan_version: number;
  plan_review: { approved?: boolean; issues?: string[] };
  guide_label: string;
  citation_note: string;
  problems: string[];
  advice: string[];
  sample: { size: number | null; steps: string; missing: string } | null;
  chapters: ChapterState[];
  active_job: GenerationJob | null;
  jobs: GenerationJob[];
}

export const LEVEL_LABELS: Record<Level, string> = {
  BACHELORS: "Bachelor's",
  PGD: "Postgraduate Diploma",
  MASTERS: "Master's",
  PHD: "PhD",
};

// ----------------------------------------------------------------------------------------------- assistant
export interface AssistantCitation {
  marker: string;
  paper_id: string;
  title: string;
  year: number | null;
}

export interface AssistantMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: AssistantCitation[];
  model?: string | null; // set on AI-written replies (labelled as AI-generated)
  reply_to?: string | null; // an answer: the question it answers
  created_at: string;
}

/** Messages as a conversation reads: each answer right after its own question, even when it arrived after a later
 * question was answered (release audit PA13). Answers without a link (older ones) stay where they were recorded. */
export function orderTurns(messages: AssistantMessage[]): AssistantMessage[] {
  const present = new Set(messages.map((m) => m.id));
  const answers = new Map<string, AssistantMessage>();
  for (const m of messages) if (m.role === "assistant" && m.reply_to && present.has(m.reply_to)) answers.set(m.reply_to, m);
  const out: AssistantMessage[] = [];
  for (const m of messages) {
    if (m.role === "assistant" && m.reply_to && present.has(m.reply_to)) continue; // placed after its question
    out.push(m);
    const answer = m.role === "user" ? answers.get(m.id) : undefined;
    if (answer) out.push(answer);
  }
  return out;
}

export interface AssistantConversation {
  id: string;
  title: string;
  updated_at: string;
}
