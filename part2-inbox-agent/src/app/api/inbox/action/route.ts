import { NextRequest, NextResponse } from "next/server";
import {
  getAllTypeStats,
  listRecentActions,
  recordInboxAction,
} from "@/lib/db";
import {
  EMAIL_TYPES,
  PROMPT_VERSION,
  type EmailType,
  type HumanAction,
  type Priority,
  type SourceItem,
} from "@/lib/types";

const VALID_ACTIONS: ReadonlySet<HumanAction> = new Set([
  "approved",
  "edited_and_sent",
  "rejected",
  "sent_to_expert",
]);

function normalizeType(val: string): EmailType {
  const lower = val.trim().toLowerCase() as EmailType;
  return EMAIL_TYPES.includes(lower) ? lower : "other";
}

function normalizePriority(val: string): Priority {
  const lower = val.trim().toLowerCase();
  if (lower === "high" || lower === "low") return lower;
  return "medium";
}

export async function GET() {
  return NextResponse.json({
    type_stats: getAllTypeStats(),
    recent_actions: listRecentActions(25),
  });
}

export async function POST(req: NextRequest) {
  try {
    const body = (await req.json()) as {
      email_id?: string;
      email_from?: string;
      email_subject?: string;
      email_body?: string;
      email_type?: string;
      priority?: string;
      reason?: string;
      original_draft?: string;
      edited_text?: string;
      human_action?: string;
      sources?: SourceItem[];
      model_name?: string;
      provider?: string;
      prompt_version?: string;
      is_dummy?: boolean;
    };

    const action = (body.human_action || "").trim() as HumanAction;
    if (!VALID_ACTIONS.has(action)) {
      return NextResponse.json(
        { detail: `Invalid human_action '${action}'.` },
        { status: 400 }
      );
    }

    const emailType = normalizeType(body.email_type || "other");
    const priority = normalizePriority(body.priority || "medium");
    const originalDraft = body.original_draft || "";
    const editedText = (body.edited_text || "").trim();

    if (action === "edited_and_sent" && !editedText) {
      return NextResponse.json(
        { detail: "Edited draft text cannot be empty for Edit & Send." },
        { status: 400 }
      );
    }

    const simulatedSent = action === "approved" || action === "edited_and_sent";

    const result = recordInboxAction({
      email_id: body.email_id || `email-${Date.now()}`,
      email_from: body.email_from || "Customer",
      email_subject: body.email_subject || "",
      email_body: body.email_body || "",
      email_type: emailType,
      priority,
      reason: body.reason || "",
      original_draft: originalDraft,
      edited_text: action === "edited_and_sent" ? editedText : "",
      human_action: action,
      simulated_sent: simulatedSent,
      sources: body.sources || [],
      model_name: body.model_name || "unknown",
      provider: body.provider || "unknown",
      prompt_version: body.prompt_version || PROMPT_VERSION,
      is_dummy: Boolean(body.is_dummy),
    });

    return NextResponse.json({
      ok: true,
      action_id: result.action_id,
      human_action: action,
      simulated_sent: simulatedSent,
      count_incremented: result.count_incremented,
      already_approved_same_id: result.already_approved_same_id,
      type_stat: result.type_stat,
      type_stats: getAllTypeStats(),
      recent_actions: listRecentActions(25),
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Failed to save action";
    return NextResponse.json({ detail: message }, { status: 400 });
  }
}
