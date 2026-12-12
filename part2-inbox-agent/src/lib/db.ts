import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import {
  AUTO_SEND_THRESHOLD,
  EMAIL_TYPES,
  type EmailType,
  type HumanAction,
  type InboxActionRecord,
  type Priority,
  type SourceItem,
  type TypeRuleStat,
} from "./types";

const DATA_DIR = path.resolve(process.cwd(), "data");
const DB_PATH = path.join(DATA_DIR, "inbox_agent.db");

let dbInstance: DatabaseSync | null = null;

function getDb(): DatabaseSync {
  if (dbInstance) return dbInstance;

  fs.mkdirSync(DATA_DIR, { recursive: true });
  const db = new DatabaseSync(DB_PATH);

  db.exec(`
    CREATE TABLE IF NOT EXISTS inbox_actions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      email_id TEXT NOT NULL,
      email_from TEXT NOT NULL,
      email_subject TEXT NOT NULL,
      email_body TEXT NOT NULL,
      email_type TEXT NOT NULL,
      priority TEXT NOT NULL,
      reason TEXT NOT NULL,
      original_draft TEXT NOT NULL,
      edited_text TEXT NOT NULL DEFAULT '',
      human_action TEXT NOT NULL,
      simulated_sent INTEGER NOT NULL DEFAULT 0,
      sources_json TEXT NOT NULL DEFAULT '[]',
      model_name TEXT NOT NULL,
      provider TEXT NOT NULL,
      prompt_version TEXT NOT NULL,
      is_dummy INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS type_stats (
      email_type TEXT PRIMARY KEY,
      consecutive_approvals INTEGER NOT NULL DEFAULT 0,
      auto_send_enabled INTEGER NOT NULL DEFAULT 0,
      updated_at TEXT NOT NULL
    );
  `);

  const now = new Date().toISOString();
  const insertType = db.prepare(
    `INSERT OR IGNORE INTO type_stats (email_type, consecutive_approvals, auto_send_enabled, updated_at)
     VALUES (?, 0, 0, ?)`
  );
  for (const t of EMAIL_TYPES) {
    insertType.run(t, now);
  }

  dbInstance = db;
  return db;
}

export function getTypeStat(emailType: EmailType): TypeRuleStat {
  const db = getDb();
  const row = db
    .prepare(
      `SELECT email_type, consecutive_approvals, auto_send_enabled, updated_at
       FROM type_stats WHERE email_type = ?`
    )
    .get(emailType) as
    | {
        email_type: EmailType;
        consecutive_approvals: number;
        auto_send_enabled: number;
        updated_at: string;
      }
    | undefined;

  if (!row) {
    return {
      email_type: emailType,
      consecutive_approvals: 0,
      auto_send_enabled: false,
      updated_at: new Date().toISOString(),
    };
  }

  return {
    email_type: row.email_type,
    consecutive_approvals: Number(row.consecutive_approvals),
    auto_send_enabled: Boolean(row.auto_send_enabled),
    updated_at: row.updated_at,
  };
}

export function getAllTypeStats(): TypeRuleStat[] {
  const db = getDb();
  const rows = db
    .prepare(
      `SELECT email_type, consecutive_approvals, auto_send_enabled, updated_at
       FROM type_stats`
    )
    .all() as Array<{
    email_type: EmailType;
    consecutive_approvals: number;
    auto_send_enabled: number;
    updated_at: string;
  }>;

  const map = new Map<EmailType, TypeRuleStat>();
  for (const r of rows) {
    map.set(r.email_type, {
      email_type: r.email_type,
      consecutive_approvals: Number(r.consecutive_approvals),
      auto_send_enabled: Boolean(r.auto_send_enabled),
      updated_at: r.updated_at,
    });
  }

  return EMAIL_TYPES.map(
    (t) =>
      map.get(t) || {
        email_type: t,
        consecutive_approvals: 0,
        auto_send_enabled: false,
        updated_at: new Date().toISOString(),
      }
  );
}

export interface LearningExample {
  human_action: string;
  email_subject: string;
  email_body: string;
  original_draft: string;
  edited_text: string;
}

/**
 * Fetch past approved and edited examples of the SAME email type
 * so future drafts learn from human feedback.
 */
export function getLearningExamples(
  emailType: EmailType,
  limit = 3
): LearningExample[] {
  const db = getDb();
  const rows = db
    .prepare(
      `SELECT human_action, email_subject, email_body, original_draft, edited_text
       FROM inbox_actions
       WHERE email_type = ?
         AND human_action IN ('approved', 'edited_and_sent')
       ORDER BY id DESC
       LIMIT ?`
    )
    .all(emailType, limit) as unknown as LearningExample[];

  return rows;
}

export function recordInboxAction(input: {
  email_id: string;
  email_from: string;
  email_subject: string;
  email_body: string;
  email_type: EmailType;
  priority: Priority;
  reason: string;
  original_draft: string;
  edited_text?: string;
  human_action: HumanAction;
  simulated_sent: boolean;
  sources?: SourceItem[];
  model_name: string;
  provider: string;
  prompt_version: string;
  is_dummy: boolean;
}): {
  action_id: number;
  type_stat: TypeRuleStat;
  count_incremented: boolean;
  already_approved_same_id: boolean;
} {
  const db = getDb();
  const now = new Date().toISOString();

  // Check if this exact email_id was already approved earlier for this email_type
  const existingApproved =
    input.human_action === "approved"
      ? db
          .prepare(
            `SELECT id FROM inbox_actions
             WHERE email_id = ? AND email_type = ? AND human_action = 'approved'
             LIMIT 1`
          )
          .get(input.email_id, input.email_type)
      : undefined;

  const alreadyApprovedSameId = Boolean(existingApproved);

  const insertResult = db
    .prepare(
      `INSERT INTO inbox_actions (
        email_id, email_from, email_subject, email_body,
        email_type, priority, reason,
        original_draft, edited_text, human_action, simulated_sent,
        sources_json, model_name, provider, prompt_version, is_dummy, created_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    )
    .run(
      input.email_id,
      input.email_from,
      input.email_subject,
      input.email_body,
      input.email_type,
      input.priority,
      input.reason,
      input.original_draft,
      input.edited_text || "",
      input.human_action,
      input.simulated_sent ? 1 : 0,
      JSON.stringify(input.sources || []),
      input.model_name,
      input.provider,
      input.prompt_version,
      input.is_dummy ? 1 : 0,
      now
    );

  // Rule of 20 update:
  // - "approved" without any edit increments consecutive_approvals ONLY for a new email_id
  // - "edited_and_sent" or "rejected" resets consecutive_approvals to 0 and stops auto_send
  const current = getTypeStat(input.email_type);
  let nextCount = current.consecutive_approvals;
  let nextAuto = current.auto_send_enabled;
  let countIncremented = false;

  if (input.human_action === "approved" && !alreadyApprovedSameId) {
    nextCount = current.consecutive_approvals + 1;
    nextAuto = nextCount >= AUTO_SEND_THRESHOLD;
    countIncremented = true;
  } else if (
    input.human_action === "edited_and_sent" ||
    input.human_action === "rejected"
  ) {
    nextCount = 0;
    nextAuto = false;
  }

  db.prepare(
    `UPDATE type_stats
     SET consecutive_approvals = ?, auto_send_enabled = ?, updated_at = ?
     WHERE email_type = ?`
  ).run(nextCount, nextAuto ? 1 : 0, now, input.email_type);

  return {
    action_id: Number(insertResult.lastInsertRowid),
    type_stat: getTypeStat(input.email_type),
    count_incremented: countIncremented,
    already_approved_same_id: alreadyApprovedSameId,
  };
}

export function listRecentActions(limit = 20): InboxActionRecord[] {
  const db = getDb();
  const rows = db
    .prepare(
      `SELECT id, email_id, email_from, email_subject, email_body,
              email_type, priority, reason, original_draft, edited_text,
              human_action, simulated_sent, model_name, provider,
              prompt_version, is_dummy, created_at
       FROM inbox_actions
       ORDER BY id DESC
       LIMIT ?`
    )
    .all(limit) as Array<{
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
    simulated_sent: number;
    model_name: string;
    provider: string;
    prompt_version: string;
    is_dummy: number;
    created_at: string;
  }>;

  return rows.map((r) => ({
    ...r,
    simulated_sent: Boolean(r.simulated_sent),
    is_dummy: Boolean(r.is_dummy),
  }));
}
