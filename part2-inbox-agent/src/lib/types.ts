export type Provider = "claude" | "gemini" | "groq";

export const EMAIL_TYPES = [
  "how to question",
  "bug or problem",
  "billing",
  "account",
  "pricing",
  "feature request",
  "complaint",
  "spam",
  "other",
] as const;

export type EmailType = (typeof EMAIL_TYPES)[number];

export type Priority = "low" | "medium" | "high";

export type HumanAction =
  | "approved"
  | "edited_and_sent"
  | "rejected"
  | "sent_to_expert"
  | "auto_sent";

export const PROMPT_VERSION = "inbox-v1.0";
export const AUTO_SEND_THRESHOLD = 20;

export interface CustomerEmail {
  id: string;
  from: string;
  subject: string;
  body: string;
}

export interface SourceItem {
  title: string;
  url: string;
  snippet?: string;
  confidence?: number;
}

export interface TypeRuleStat {
  email_type: EmailType;
  consecutive_approvals: number;
  auto_send_enabled: boolean;
  updated_at: string;
}

export interface InboxActionRecord {
  id: number;
  email_id: string;
  email_from: string;
  email_subject: string;
  email_body: string;
  email_type: EmailType;
  priority: Priority;
  reason: string;
  original_draft: string;
  edited_text: string;
  human_action: HumanAction;
  simulated_sent: boolean;
  model_name: string;
  provider: string;
  prompt_version: string;
  is_dummy: boolean;
  created_at: string;
}

export interface AnalyzeResponse {
  ok: boolean;
  error_message: string;
  keep_for_human: boolean;
  email_type: EmailType;
  priority: Priority;
  reason: string;
  draft_reply: string;
  sources: SourceItem[];
  kb_answer: string;
  kb_confidence: number;
  kb_needs_human: boolean;
  kb_human_task_id: number | null;
  part1_reachable: boolean;
  learning_examples_used: number;
  auto_sent: boolean;
  simulated_sent: boolean;
  consecutive_approvals: number;
  auto_send_enabled: boolean;
  provider: string;
  model: string;
  prompt_version: string;
  is_dummy: boolean;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}
