export type Rec = Record<string, unknown>;

export interface Me {
  oid: string | null;
  upn: string | null;
  roles: string[];
  capabilities: string[];
  auth_time: number | null;
  step_up_seconds: number;
}

/** The only thing a relationship manager is ever sent about a presentation. */
export interface NeutralCase {
  presentation_ref: string;
  status: string;
}

export interface CaseSummary {
  presentation_ref: string;
  credit_ref: string;
  presentation_date: string | null;
  place: string;
  amount: string;
  currency: string;
  state: string;
  supervisor_risk: string;
  issue_by: string | null;
  received_at: string | null;
  awaiting_my_signature: string[];
  overlays?: { hold: boolean; stopped: boolean; manual_queue: boolean };
}

/** A gate the workflow re-opened because its fee quote ran out before anybody signed: the journal's reason and number, and what became of the gate it replaced. */
export interface GateReopen {
  gate: string | null;
  reopen_no: number | null;
  reason: string | null;
  reopened_at: string | null;
  previous_gate_id: string | null;
  previous_status: string | null;
  previous_deadline: string | null;
  previous_closed_at: string | null;
}

export interface OpenGate {
  gate: string;
  gate_id: string;
  required_role: string;
  opened_at: string | null;
  deadline: string | null;
  evidence_hash: string;
  can_sign: boolean;
  blocked_reason: string | null;
  reopen?: GateReopen | null;
}

export interface DocumentInfo {
  document_id: string;
  declared_type: string;
  content_type: string;
  size_bytes: number;
  page_count: number | null;
  malware_status: string;
  prompt_shield_status: string;
  layout_status: string;
  quarantined: boolean;
  malware_signature: string | null;
  shield_detail: string | null;
  layout_error: string | null;
}

export interface Finding {
  finding_id: string;
  category: string | null;
  severity: string | null;
  requirement: string | null;
  observed: string | null;
  reasoning: string | null;
  ucp_citation: Rec | null;
  isbp_citation: Rec | null;
  other_citations: Rec[];
  confidence: number | null;
  notice_text: string | null;
  examiner_hint: string | null;
  document_ids: string[];
  decision: { action: string; reason_code: string | null; edited_text: string | null; decided_at: string | null; editor_upn: string | null } | null;
  edited_by_me: boolean;
  needs_second_examiner: boolean;
}

export interface Clock {
  clock_type: string;
  due_at: string | null;
  fired_at: string | null;
  caught_up: boolean | null;
}

export interface UsdEquivalent {
  amount: string | null;
  currency: string;
  label: string;
  limit_usd: string;
  requires_g4: boolean | null;
}

export interface CaseDetail {
  presentation_ref: string;
  credit_ref: string;
  presentation_date: string | null;
  place: string;
  amount: string;
  currency: string;
  state: string;
  terminal: boolean;
  supervisor_risk: string;
  state_since: string | null;
  issue_by: string | null;
  handoff_target_by: string | null;
  overlays?: { hold: boolean; stopped: boolean; manual_queue: boolean };
  clocks?: Clock[];
  banking_day?: number | null;
  banking_days_to_issue_by?: number | null;
  usd_equivalent: UsdEquivalent;
  open_gates: OpenGate[];
  documents?: DocumentInfo[];
  review?: { total: number; reviewed: number; pending: number };
  findings?: Finding[];
  memo?: Rec | null;
  compliance?: Rec | null;
  signers?: { gate: string; decision: string; approver_upn: string; role: string; signed_at: string | null }[];
  payment?: Rec | null;
}

export interface ReviewField {
  field_row_id: string;
  document_id: string;
  document_type: string | null;
  field_id: string;
  label: string;
  page: number | null;
  present: boolean;
  value: string | null;
  original: string | null;
  translation: string | null;
  transliteration: string | null;
  value_type: string | null;
  currency: string | null;
  unit: string | null;
  calendar: string | null;
  bbox: number[] | null;
  confidence: number | null;
  reason_codes: string[];
  review_status: "pending" | "confirmed" | "edited" | "rejected";
  low_confidence: boolean;
  absent: boolean;
}

export interface PageBoxes {
  unit: string | null;
  width: number | null;
  height: number | null;
  image_width_px: number | null;
  image_height_px: number | null;
  fields: { field_row_id: string; bbox: number[] | null; bbox_px: number[] | null }[];
}

export interface PageLayout {
  document_id: string;
  page: number;
  width: number | null;
  height: number | null;
  unit: string | null;
}

export interface FieldsResponse {
  presentation_ref: string;
  documents: DocumentInfo[];
  fields: ReviewField[];
  summary: { total: number; pending: number; reviewed: number; complete: boolean; locked?: boolean; awaiting_extraction?: string[]; not_processed?: string[] };
  low_confidence_threshold: number | null;
}

export interface Notice {
  notice_id: string;
  presentation_ref: string;
  kind: string;
  gate: string | null;
  subject: string;
  body: string;
  deadline_at: string | null;
  deep_link: string | null;
  created_at: string | null;
  read: boolean;
}

export interface QueueItem {
  presentation_ref: string;
  credit_ref: string;
  state: string;
  supervisor_risk: string;
  deadline: string | null;
  deadline_kind: string | null;
  issue_by: string | null;
  overdue: boolean;
  banking_day: number | null;
  banking_days_to_issue_by: number | null;
  open_gates: string[];
  overlays: { hold: boolean; stopped: boolean; manual_queue: boolean };
  manual_queue?: ManualQueueDetail;
}

/** Why a case is in the manual queue and what became of the resume requests so far (fixed codes from the journal). */
export interface ManualQueueDetail {
  reason: string | null;
  area: string | null;
  entered_at: string | null;
  resume_requests: number;
  last_resume: { stage: string; reason: string | null; area: string | null; at: string | null } | null;
} 

export interface TimelineItem extends Rec {
  at: string | null;
  kind: string;
  title: string;
}

export interface ReplayGate {
  gate_id: string;
  gate: string;
  status: string;
  opened_at: string | null;
  deadline: string | null;
  closed_at: string | null;
  reopen: GateReopen | null;
  replaced_by: string | null;
}

export interface ReplayResponse {
  presentation_ref: string;
  case: Rec | null;
  timeline: TimelineItem[];
  clocks: Clock[];
  gates: ReplayGate[];
  journal: import("./canonical").JournalRow[];
  journal_verification: { ok: boolean; count: number; broken_seq: number | null; reason: string | null };
  decision_records: Rec[];
}

export interface AgentState {
  agent: string;
  state: string;
  /** True while layer 1 (workflow) is stopped but the gateway value was not written or not confirmed (the agent is stopped inside the workflow only). */
  split?: boolean;
  changed_by?: string | null;
  changed_at?: string | null;
  reason?: string | null;
}
