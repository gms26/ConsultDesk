import { NextRequest, NextResponse } from "next/server";
import { getConfig } from "@/lib/config";
import {
  getAllTypeStats,
  getLearningExamples,
  getTypeStat,
  recordInboxAction,
} from "@/lib/db";
import { generateText } from "@/lib/llm";
import {
  EMAIL_TYPES,
  PROMPT_VERSION,
  type AnalyzeResponse,
  type EmailType,
  type Priority,
  type SourceItem,
} from "@/lib/types";

interface Part1AskResponse {
  answer?: string;
  sources?: SourceItem[];
  confidence?: number;
  needs_human?: boolean;
  human_task_id?: number | null;
}

function normalizeEmailType(raw?: string): EmailType {
  const val = (raw || "").trim().toLowerCase();
  const matched = EMAIL_TYPES.find((t) => t === val);
  if (matched) return matched;
  if (val.includes("how") || val.includes("question")) return "how to question";
  if (val.includes("bug") || val.includes("problem") || val.includes("error")) return "bug or problem";
  if (val.includes("bill") || val.includes("invoice") || val.includes("refund")) return "billing";
  if (val.includes("account") || val.includes("login") || val.includes("password")) return "account";
  if (val.includes("pric") || val.includes("plan") || val.includes("cost")) return "pricing";
  if (val.includes("feature") || val.includes("request")) return "feature request";
  if (val.includes("complaint") || val.includes("angry") || val.includes("unhappy")) return "complaint";
  if (val.includes("spam") || val.includes("promo")) return "spam";
  return "other";
}

function normalizePriority(raw?: string): Priority {
  const val = (raw || "").trim().toLowerCase();
  if (val === "high" || val === "low") return val;
  return "medium";
}

function classifyHeuristic(subject: string, body: string): {
  email_type: EmailType;
  priority: Priority;
  reason: string;
} {
  const text = `${subject} ${body}`.toLowerCase();

  let email_type: EmailType = "other";
  let reason = "General inquiry matched default classification rules.";

  if (/(buy followers|crypto giveaway|seo backlinks|viagra|win a prize)/.test(text)) {
    email_type = "spam";
    reason = "Detected promotional/spam keywords in message.";
  } else if (/(unacceptable|terrible|disappointed|cancel immediately|worst|complaint)/.test(text)) {
    email_type = "complaint";
    reason = "Customer expressed dissatisfaction or raised a complaint.";
  } else if (/(how much|pricing|discount|cost|quote|plan price)/.test(text)) {
    email_type = "pricing";
    reason = "Customer is asking about pricing, plans, or discounts.";
  } else if (/(invoice|refund|billing|charged|payment failed|stripe|credit card)/.test(text)) {
    email_type = "billing";
    reason = "Email mentions billing, invoices, payments, or refunds.";
  } else if (/(login|password|account|locked|change email|access)/.test(text)) {
    email_type = "account";
    reason = "Email relates to account access, login, or account settings.";
  } else if (/(bug|error|broken|not working|500|crash|fail|issue)/.test(text)) {
    email_type = "bug or problem";
    reason = "Email reports an error, broken behavior, or technical problem.";
  } else if (/(feature request|wish you had|could you add|enhancement|new feature)/.test(text)) {
    email_type = "feature request";
    reason = "Customer is requesting a new feature or enhancement.";
  } else if (/(how to|how do i|can we|can i|setup|configure|import|newsletter|email campaign)/.test(text)) {
    email_type = "how to question";
    reason = "Customer is asking how to use or configure a feature.";
  }

  let priority: Priority = "medium";
  if (/(urgent|asap|down|broken|immediately|cannot login|charged twice|complaint)/.test(text)) {
    priority = "high";
  } else if (email_type === "spam" || /(wondering|curious|whenever|nice to have)/.test(text)) {
    priority = "low";
  }

  return { email_type, priority, reason };
}

function parseJsonSafe<T>(raw: string): T | null {
  const cleaned = raw
    .trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "");
  try {
    return JSON.parse(cleaned) as T;
  } catch {
    const match = cleaned.match(/\{[\s\S]*\}/);
    if (!match) return null;
    try {
      return JSON.parse(match[0]) as T;
    } catch {
      return null;
    }
  }
}

export async function POST(req: NextRequest) {
  let emailId = `email-${Date.now()}`;
  let from = "Customer";
  let subject = "";
  let body = "";
  let provider: string | undefined;

  try {
    const payload = (await req.json()) as {
      id?: string;
      subject?: string;
      from?: string;
      body?: string;
      provider?: string;
    };
    emailId = payload.id || emailId;
    from = payload.from || "Customer";
    subject = payload.subject || "";
    body = payload.body || "";
    provider = payload.provider;
  } catch {
    return NextResponse.json({ detail: "Invalid JSON request body." }, { status: 400 });
  }

  if (!body.trim()) {
    return NextResponse.json({ detail: "Email body cannot be empty." }, { status: 400 });
  }

  const cfg = getConfig();
  const heuristic = classifyHeuristic(subject, body);

  // Step 1: Classify email (type, priority, short reason) WITHOUT seeing true_labels.json
  let emailType: EmailType = heuristic.email_type;
  let priority: Priority = heuristic.priority;
  let reason: string = heuristic.reason;
  let modelError = "";

  const classifySystem =
    "You classify customer support emails. Return ONLY valid JSON with keys: email_type, priority, reason. " +
    `email_type MUST be one of: ${EMAIL_TYPES.map((t) => `"${t}"`).join(", ")}. ` +
    'priority MUST be one of: "low", "medium", "high". ' +
    "reason must be a short 1-sentence explanation.";

  const classifyPrompt = `From: ${from}\nSubject: ${subject}\nBody:\n${body}`;

  const totalStart = performance.now();
  let clsInputTokens = 0;
  let clsOutputTokens = 0;

  try {
    const clsRes = await generateText({
      prompt: classifyPrompt,
      system: classifySystem,
      provider,
      dummyFallback: JSON.stringify(heuristic),
    });
    clsInputTokens = clsRes.input_tokens;
    clsOutputTokens = clsRes.output_tokens;
    const clsParsed = parseJsonSafe<{
      email_type?: string;
      priority?: string;
      reason?: string;
    }>(clsRes.text);
    if (clsParsed) {
      emailType = normalizeEmailType(clsParsed.email_type);
      priority = normalizePriority(clsParsed.priority);
      reason = (clsParsed.reason || heuristic.reason).trim();
    }
  } catch (err) {
    modelError = err instanceof Error ? err.message : "Classification model call failed.";
  }

  // Step 2: Call Part 1 Knowledge Brain /ask API (NO duplicate search code in Part 2!)
  const questionForPart1 = `${subject ? subject + ": " : ""}${body}`.slice(0, 600);
  let kbAnswer = "";
  let sources: SourceItem[] = [];
  let kbConfidence = 0;
  let kbNeedsHuman = false;
  let kbHumanTaskId: number | null = null;
  let part1Reachable = false;
  let part1Error = "";

  try {
    const kbRes = await fetch(`${cfg.part1Url}/ask`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        question: questionForPart1,
        provider,
        limit: 3,
      }),
    });

    if (kbRes.ok) {
      part1Reachable = true;
      const kbData = (await kbRes.json()) as Part1AskResponse;
      kbAnswer = kbData.answer || "";
      sources = kbData.sources || [];
      kbConfidence = typeof kbData.confidence === "number" ? kbData.confidence : 0;
      kbNeedsHuman =
        Boolean(kbData.needs_human) || kbAnswer.toLowerCase().includes("i don't know");
      kbHumanTaskId = kbData.human_task_id ?? null;
    } else {
      let detail = "";
      try {
        const errJson = (await kbRes.json()) as { detail?: string };
        detail = errJson.detail || "";
      } catch {
        detail = await kbRes.text();
      }
      part1Error = `Part 1 /ask failed (HTTP ${kbRes.status})${detail ? `: ${detail}` : ""}`;
    }
  } catch (err) {
    part1Error = `Part 1 API is unreachable at ${cfg.part1Url} (${
      err instanceof Error ? err.message : "network error"
    }).`;
  }

  // If Part 1 is down OR classification model failed -> return clear error and keep email for human!
  if (!part1Reachable || modelError) {
    const combinedError = [part1Error, modelError].filter(Boolean).join(" | ");
    const stat = getTypeStat(emailType);
    const failResponse: AnalyzeResponse & { type_stats: ReturnType<typeof getAllTypeStats> } = {
      ok: false,
      error_message: `${combinedError} Email kept for human review.`,
      keep_for_human: true,
      email_type: emailType,
      priority,
      reason,
      draft_reply: "",
      sources: [],
      kb_answer: kbAnswer,
      kb_confidence: 0,
      kb_needs_human: true,
      kb_human_task_id: null,
      part1_reachable: part1Reachable,
      learning_examples_used: 0,
      auto_sent: false,
      simulated_sent: false,
      consecutive_approvals: stat.consecutive_approvals,
      auto_send_enabled: stat.auto_send_enabled,
      provider: provider || cfg.defaultProvider,
      model: "unavailable",
      prompt_version: PROMPT_VERSION,
      is_dummy: false,
      duration_ms: Math.round(performance.now() - totalStart),
      input_tokens: clsInputTokens,
      output_tokens: clsOutputTokens,
      total_tokens: clsInputTokens + clsOutputTokens,
      type_stats: getAllTypeStats(),
    };
    return NextResponse.json(failResponse, { status: 200 });
  }

  // Step 3: Load past approved & edited examples of SAME type from SQLite (Learning!)
  const learningExamples = getLearningExamples(emailType, 3);
  const learningText = learningExamples
    .map((ex, idx) => {
      if (ex.human_action === "edited_and_sent" && ex.edited_text) {
        return (
          `[Past Human Edit #${idx + 1} - Type: ${emailType}]\n` +
          `Customer Subject: ${ex.email_subject}\n` +
          `Old AI Draft:\n${ex.original_draft.slice(0, 400)}\n` +
          `Human Edited Final Reply (prefer this style):\n${ex.edited_text.slice(0, 500)}`
        );
      }
      return (
        `[Past Approved Example #${idx + 1} - Type: ${emailType}]\n` +
        `Customer Subject: ${ex.email_subject}\n` +
        `Approved Reply:\n${ex.original_draft.slice(0, 500)}`
      );
    })
    .join("\n\n");

  const sourceLinksText =
    sources.map((s) => `- ${s.title}: ${s.url}`).join("\n") ||
    "- No matching help center links found";

  const dummyReplyBody = kbNeedsHuman
    ? `Thank you for reaching out about "${subject || "your inquiry"}".\n\n` +
      `Our Knowledge Brain did not find a confident answer in the Brilliant Directories help center. ` +
      `Could you share a bit more detail about what you are trying to configure, or our human team will check and get back to you${
        kbHumanTaskId ? ` (Ref: Task #${kbHumanTaskId})` : ""
      }.\n\n` +
      `Best regards,\nConsultDesk Support`
    : `Thanks for reaching out about "${subject || "your Brilliant Directories site"}".\n\n` +
      `Based on our Brilliant Directories documentation:\n${kbAnswer}\n\n` +
      `Helpful guides:\n${sourceLinksText}\n\n` +
      `Best regards,\nConsultDesk Support`;

  const dummyDraft =
    `[DUMMY CLAUDE DRAFT - Add ANTHROPIC_API_KEY in .env for real Claude]\n\n` +
    `Hi ${from.split("@")[0] || "there"},\n\n` +
    dummyReplyBody;

  const draftSystem =
    "You are ConsultDesk's Inbox Agent. Write ONLY the customer reply email text (no JSON, no markdown code fence). " +
    "RULES:\n" +
    "1. Use ONLY facts present in the Part 1 Knowledge Brain answer. Do NOT invent product facts.\n" +
    "2. If Part 1 says it does not know (needs_human=true), ask ONE clear clarifying question OR state that our human team will check and follow up.\n" +
    "3. Include relevant source URLs at the end when available.\n" +
    "4. Match the tone and corrections shown in past approved/edited examples of the same email type when provided.";

  const draftPrompt =
    `Email Type: ${emailType}\nPriority: ${priority}\nFrom: ${from}\nSubject: ${subject}\nCustomer Email:\n${body}\n\n` +
    `Part 1 Needs Human (Don't Know): ${kbNeedsHuman}\n` +
    `Part 1 Knowledge Brain Answer (Use ONLY these facts):\n${kbAnswer}\n\n` +
    `Source Links:\n${sourceLinksText}\n\n` +
    (learningText ? `Past Approved & Edited Examples of "${emailType}":\n${learningText}` : "");

  let draftReply = "";
  let usedProvider = provider || cfg.defaultProvider;
  let usedModel = "unknown";
  let isDummy = false;
  let draftInputTokens = 0;
  let draftOutputTokens = 0;

  try {
    const draftRes = await generateText({
      prompt: draftPrompt,
      system: draftSystem,
      provider,
      dummyFallback: dummyDraft,
    });
    draftReply = draftRes.text;
    usedProvider = draftRes.provider;
    usedModel = draftRes.model;
    isDummy = draftRes.is_dummy;
    draftInputTokens = draftRes.input_tokens;
    draftOutputTokens = draftRes.output_tokens;
  } catch (err) {
    const stat = getTypeStat(emailType);
    const failResponse: AnalyzeResponse & { type_stats: ReturnType<typeof getAllTypeStats> } = {
      ok: false,
      error_message: `Draft generation failed (${
        err instanceof Error ? err.message : "unknown model error"
      }). Email kept for human review.`,
      keep_for_human: true,
      email_type: emailType,
      priority,
      reason,
      draft_reply: "",
      sources,
      kb_answer: kbAnswer,
      kb_confidence: kbConfidence,
      kb_needs_human: true,
      kb_human_task_id: kbHumanTaskId,
      part1_reachable: part1Reachable,
      learning_examples_used: learningExamples.length,
      auto_sent: false,
      simulated_sent: false,
      consecutive_approvals: stat.consecutive_approvals,
      auto_send_enabled: stat.auto_send_enabled,
      provider: usedProvider,
      model: usedModel,
      prompt_version: PROMPT_VERSION,
      is_dummy: false,
      duration_ms: Math.round(performance.now() - totalStart),
      input_tokens: clsInputTokens,
      output_tokens: clsOutputTokens,
      total_tokens: clsInputTokens + clsOutputTokens,
      type_stats: getAllTypeStats(),
    };
    return NextResponse.json(failResponse, { status: 200 });
  }

  // Step 4: Check Rule of 20 (simulated auto-send if enabled for this email type & Part 1 was confident)
  const stat = getTypeStat(emailType);
  let autoSent = false;
  let simulatedSent = false;

  if (stat.auto_send_enabled && !kbNeedsHuman) {
    autoSent = true;
    simulatedSent = true;
    recordInboxAction({
      email_id: emailId,
      email_from: from,
      email_subject: subject,
      email_body: body,
      email_type: emailType,
      priority,
      reason,
      original_draft: draftReply,
      edited_text: "",
      human_action: "auto_sent",
      simulated_sent: true,
      sources,
      model_name: usedModel,
      provider: usedProvider,
      prompt_version: PROMPT_VERSION,
      is_dummy: isDummy,
    });
  }

  const totalInputTokens = clsInputTokens + draftInputTokens;
  const totalOutputTokens = clsOutputTokens + draftOutputTokens;

  const okResponse: AnalyzeResponse & { type_stats: ReturnType<typeof getAllTypeStats> } = {
    ok: true,
    error_message: "",
    keep_for_human: kbNeedsHuman,
    email_type: emailType,
    priority,
    reason,
    draft_reply: draftReply,
    sources,
    kb_answer: kbAnswer,
    kb_confidence: kbConfidence,
    kb_needs_human: kbNeedsHuman,
    kb_human_task_id: kbHumanTaskId,
    part1_reachable: part1Reachable,
    learning_examples_used: learningExamples.length,
    auto_sent: autoSent,
    simulated_sent: simulatedSent,
    consecutive_approvals: stat.consecutive_approvals,
    auto_send_enabled: stat.auto_send_enabled,
    provider: usedProvider,
    model: usedModel,
    prompt_version: PROMPT_VERSION,
    is_dummy: isDummy,
    duration_ms: Math.round(performance.now() - totalStart),
    input_tokens: totalInputTokens,
    output_tokens: totalOutputTokens,
    total_tokens: totalInputTokens + totalOutputTokens,
    type_stats: getAllTypeStats(),
  };

  return NextResponse.json(okResponse, { status: 200 });
}
