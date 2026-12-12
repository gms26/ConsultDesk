"use client";

import { useEffect, useState } from "react";
import type {
  AnalyzeResponse,
  CustomerEmail,
  HumanAction,
  InboxActionRecord,
  Provider,
  TypeRuleStat,
} from "@/lib/types";

interface QueueItem extends CustomerEmail {
  analysis: AnalyzeResponse | null;
  draftText: string;
  lastAction: HumanAction | null;
  lastActionSimulatedSent: boolean;
}

interface InboxReviewProps {
  provider: Provider;
}

export default function InboxReview({ provider }: InboxReviewProps) {
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [typeStats, setTypeStats] = useState<TypeRuleStat[]>([]);
  const [recentActions, setRecentActions] = useState<InboxActionRecord[]>([]);
  const [loadingLoad, setLoadingLoad] = useState(true);
  const [analyzing, setAnalyzing] = useState(false);
  const [savingAction, setSavingAction] = useState(false);
  const [uiError, setUiError] = useState("");
  const [statusBanner, setStatusBanner] = useState("");

  useEffect(() => {
    fetch("/api/inbox/emails")
      .then((r) => r.json())
      .then(
        (data: {
          emails?: CustomerEmail[];
          load_error?: string;
          type_stats?: TypeRuleStat[];
          recent_actions?: InboxActionRecord[];
        }) => {
          const loaded = (data.emails || []).map((em) => ({
            ...em,
            analysis: null,
            draftText: "",
            lastAction: null,
            lastActionSimulatedSent: false,
          }));
          setQueue(loaded);
          if (loaded.length > 0) setSelectedId(loaded[0].id);
          if (data.type_stats) setTypeStats(data.type_stats);
          if (data.recent_actions) setRecentActions(data.recent_actions);
          if (data.load_error) setUiError(data.load_error);
        }
      )
      .catch((err) => {
        setUiError(err instanceof Error ? err.message : "Failed to load data/emails.json");
      })
      .finally(() => setLoadingLoad(false));
  }, []);

  const selected = queue.find((item) => item.id === selectedId) || queue[0] || null;

  function updateSelected(patch: Partial<QueueItem>) {
    if (!selected) return;
    setQueue((prev) =>
      prev.map((item) => (item.id === selected.id ? { ...item, ...patch } : item))
    );
  }

  function addEmail() {
    const newId = `email-${String(queue.length + 1).padStart(3, "0")}`;
    const newItem: QueueItem = {
      id: newId,
      from: "customer@example.com",
      subject: "New customer inquiry",
      body: "",
      analysis: null,
      draftText: "",
      lastAction: null,
      lastActionSimulatedSent: false,
    };
    setQueue((prev) => [newItem, ...prev]);
    setSelectedId(newId);
    setUiError("");
    setStatusBanner("");
  }

  async function analyzeSelected() {
    if (!selected) return;
    if (!selected.body.trim()) {
      setUiError("Email body cannot be empty.");
      return;
    }

    setAnalyzing(true);
    setUiError("");
    setStatusBanner("");

    try {
      const res = await fetch("/api/inbox/analyze", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          id: selected.id,
          from: selected.from,
          subject: selected.subject,
          body: selected.body,
          provider,
        }),
      });
      const data = (await res.json()) as AnalyzeResponse & {
        detail?: string;
        type_stats?: TypeRuleStat[];
      };
      if (!res.ok) {
        throw new Error(data.detail || "Analyze request failed");
      }

      if (data.type_stats) setTypeStats(data.type_stats);

      updateSelected({
        analysis: data,
        draftText: data.draft_reply || "",
        lastAction: data.auto_sent ? "auto_sent" : null,
        lastActionSimulatedSent: data.simulated_sent,
      });

      if (!data.ok && data.error_message) {
        setUiError(data.error_message);
      } else if (data.auto_sent) {
        setStatusBanner(
          `[SIMULATED AUTO-SEND] Rule of 20 is active for "${data.email_type}" (${data.consecutive_approvals}/20). Simulated email sent to ${selected.from}.`
        );
        // Refresh recent actions log from SQLite
        fetch("/api/inbox/action")
          .then((r) => r.json())
          .then((actData: { recent_actions?: InboxActionRecord[] }) => {
            if (actData.recent_actions) setRecentActions(actData.recent_actions);
          })
          .catch(() => {});
      }
    } catch (err) {
      setUiError(
        `${err instanceof Error ? err.message : "Analyze failed"} — Email kept for human review.`
      );
    } finally {
      setAnalyzing(false);
    }
  }

  async function submitHumanAction(action: Exclude<HumanAction, "auto_sent">) {
    if (!selected || !selected.analysis) return;

    const originalDraft = selected.analysis.draft_reply;
    const editedText = selected.draftText;
    const wasEdited = editedText.trim() !== originalDraft.trim();

    if (action === "approved" && wasEdited) {
      setUiError(
        'You changed the draft text. Click "Edit & Send" to save your edit (or restore the original draft to "Approve & Send" without edits).'
      );
      return;
    }

    setSavingAction(true);
    setUiError("");
    setStatusBanner("");

    try {
      const res = await fetch("/api/inbox/action", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          email_id: selected.id,
          email_from: selected.from,
          email_subject: selected.subject,
          email_body: selected.body,
          email_type: selected.analysis.email_type,
          priority: selected.analysis.priority,
          reason: selected.analysis.reason,
          original_draft: originalDraft,
          edited_text: action === "edited_and_sent" ? editedText : "",
          human_action: action,
          sources: selected.analysis.sources,
          model_name: selected.analysis.model,
          provider: selected.analysis.provider,
          prompt_version: selected.analysis.prompt_version,
          is_dummy: selected.analysis.is_dummy,
        }),
      });
      const data = (await res.json()) as {
        detail?: string;
        action_id?: number;
        simulated_sent?: boolean;
        count_incremented?: boolean;
        already_approved_same_id?: boolean;
        type_stat?: TypeRuleStat;
        type_stats?: TypeRuleStat[];
        recent_actions?: InboxActionRecord[];
      };

      if (!res.ok) {
        throw new Error(data.detail || "Failed to save action in SQLite");
      }

      if (data.type_stats) setTypeStats(data.type_stats);
      if (data.recent_actions) setRecentActions(data.recent_actions);

      updateSelected({
        lastAction: action,
        lastActionSimulatedSent: Boolean(data.simulated_sent),
      });

      const dupNote = data.already_approved_same_id
        ? " (Same email_id was already approved earlier — 20-rule count unchanged.)"
        : "";
      const statText = data.type_stat
        ? ` Type "${data.type_stat.email_type}" count: ${data.type_stat.consecutive_approvals}/20 (Auto-Send: ${
            data.type_stat.auto_send_enabled ? "ON" : "OFF"
          }).${dupNote}`
        : "";

      if (data.simulated_sent) {
        setStatusBanner(
          `[SIMULATED SEND ONLY — No real email sent] Action #${data.action_id} (${action}) saved to SQLite.${statText}`
        );
      } else {
        setStatusBanner(
          `Action #${data.action_id} (${action}) saved to SQLite.${statText}`
        );
      }
    } catch (err) {
      setUiError(err instanceof Error ? err.message : "Failed to save action");
    } finally {
      setSavingAction(false);
    }
  }

  const activeStat = selected?.analysis
    ? typeStats.find((t) => t.email_type === selected.analysis?.email_type)
    : undefined;

  return (
    <div className="space-y-6">
      {/* Rule of 20 Live Status Bar */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-800">
            Rule of 20 — Consecutive Unedited Approvals & Simulated Auto-Send Status
          </h2>
          <span className="text-xs text-slate-500">
            20 straight approvals = Auto-Send ON • 1 edit or reject = reset to 0 & OFF
          </span>
        </div>
        <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-5">
          {typeStats.map((st) => (
            <div
              key={st.email_type}
              className={`rounded-lg border px-3 py-2 text-xs ${
                st.auto_send_enabled
                  ? "border-emerald-300 bg-emerald-50 text-emerald-900"
                  : "border-slate-200 bg-slate-50 text-slate-700"
              }`}
            >
              <div className="truncate font-semibold">{st.email_type}</div>
              <div className="mt-0.5 flex items-center justify-between">
                <span>{st.consecutive_approvals} / 20</span>
                <span className="font-semibold">
                  {st.auto_send_enabled ? "AUTO ON" : "AUTO OFF"}
                </span>
              </div>
            </div>
          ))}
        </div>
      </section>

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: Customer Emails Queue (from data/emails.json) */}
        <aside className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-4">
          <div className="mb-3 flex items-center justify-between">
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Customer Emails ({queue.length})
              </h2>
              <p className="text-xs text-slate-500">
                Loaded from <code>data/emails.json</code>
              </p>
            </div>
            <button
              onClick={addEmail}
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              + Add Email
            </button>
          </div>

          {loadingLoad ? (
            <p className="text-xs text-slate-500">Loading emails...</p>
          ) : queue.length === 0 ? (
            <p className="text-xs text-slate-500">
              No emails found in <code>data/emails.json</code>.
            </p>
          ) : (
            <div className="space-y-2">
              {queue.map((item) => {
                const isActive = selected?.id === item.id;
                return (
                  <button
                    key={item.id}
                    onClick={() => {
                      setSelectedId(item.id);
                      setUiError("");
                      setStatusBanner("");
                    }}
                    className={`w-full rounded-lg border p-3 text-left transition ${
                      isActive
                        ? "border-blue-500 bg-blue-50/50"
                        : "border-slate-200 bg-white hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-medium text-slate-500">
                        {item.id} • {item.from}
                      </span>
                      {item.lastAction ? (
                        <span className="shrink-0 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">
                          {item.lastAction}
                        </span>
                      ) : item.analysis?.keep_for_human ? (
                        <span className="shrink-0 rounded-full bg-rose-100 px-2 py-0.5 text-[10px] font-semibold text-rose-800">
                          Human Needed
                        </span>
                      ) : item.analysis ? (
                        <span className="shrink-0 rounded-full bg-blue-100 px-2 py-0.5 text-[10px] font-semibold text-blue-800">
                          Draft Ready
                        </span>
                      ) : (
                        <span className="shrink-0 rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                          Pending
                        </span>
                      )}
                    </div>
                    <div className="mt-1 truncate text-sm font-semibold text-slate-900">
                      {item.subject || "(No subject)"}
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-xs text-slate-600">
                      {item.body || "(Empty email body)"}
                    </p>
                  </button>
                );
              })}
            </div>
          )}
        </aside>

        {/* Right: Review Panel */}
        <section className="space-y-5 lg:col-span-8">
          {selected && (
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold text-slate-900">
                    Original Customer Email ({selected.id})
                  </h2>
                  <p className="text-xs text-slate-500">
                    Model does NOT see <code>data/true_labels.json</code>
                  </p>
                </div>
                <button
                  onClick={analyzeSelected}
                  disabled={analyzing}
                  className="rounded-lg bg-blue-600 px-5 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {analyzing ? "Calling Part 1 & Drafting..." : "Classify & Draft Reply"}
                </button>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">From</label>
                  <input
                    type="text"
                    value={selected.from}
                    onChange={(e) => updateSelected({ from: e.target.value })}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">Subject</label>
                  <input
                    type="text"
                    value={selected.subject}
                    onChange={(e) => updateSelected({ subject: e.target.value })}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </div>
              </div>

              <div className="mt-3">
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  Email Body
                </label>
                <textarea
                  rows={4}
                  value={selected.body}
                  onChange={(e) => updateSelected({ body: e.target.value })}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                />
              </div>

              {uiError && (
                <div className="mt-4 rounded-lg border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900">
                  <strong>Notice / Error:</strong> {uiError}
                </div>
              )}

              {statusBanner && (
                <div className="mt-4 rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
                  {statusBanner}
                </div>
              )}
            </div>
          )}

          {selected?.analysis && (
            <div className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
              {/* Classification Badges */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full bg-blue-100 px-3 py-1 text-xs font-semibold text-blue-800">
                    Type: {selected.analysis.email_type}
                  </span>
                  <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-700">
                    Priority: {selected.analysis.priority}
                  </span>
                  {activeStat && (
                    <span className="rounded-full bg-purple-100 px-3 py-1 text-xs font-semibold text-purple-800">
                      20-Rule: {activeStat.consecutive_approvals}/20 (
                      {activeStat.auto_send_enabled ? "Auto-Send ON" : "Auto-Send OFF"})
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 text-xs">
                  {selected.analysis.is_dummy && (
                    <span className="rounded-full bg-amber-100 px-2.5 py-0.5 font-semibold text-amber-800">
                      DUMMY CLAUDE
                    </span>
                  )}
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-700">
                    {selected.analysis.provider} ({selected.analysis.model}) •{" "}
                    {selected.analysis.prompt_version} •{" "}
                    {selected.analysis.duration_ms}ms •{" "}
                    {selected.analysis.total_tokens} tok
                  </span>
                </div>
              </div>

              <div className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
                <strong>Short Reason:</strong> {selected.analysis.reason}
                {" • "}
                <strong>Past same-type examples used for learning:</strong>{" "}
                {selected.analysis.learning_examples_used}
              </div>

              {selected.lastActionSimulatedSent && (
                <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-2.5 text-xs font-semibold text-blue-900">
                  SIMULATED SEND ONLY — No real email was sent (action:{" "}
                  {selected.lastAction}).
                </div>
              )}

              {selected.analysis.kb_needs_human && (
                <div className="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                  <strong>Part 1 Needs Human / Low Confidence:</strong>{" "}
                  {selected.analysis.part1_reachable
                    ? `Part 1 replied with ${Math.round(
                        selected.analysis.kb_confidence * 100
                      )}% confidence${
                        selected.analysis.kb_human_task_id
                          ? ` (Human Task #${selected.analysis.kb_human_task_id})`
                          : ""
                      }. Draft asks for clarification / human follow-up without inventing facts.`
                    : "Part 1 API was unreachable. Email kept for human review."}
                </div>
              )}

              {/* Draft Reply Editor + 4 Human Actions */}
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <label className="text-sm font-semibold text-slate-800">
                    Draft Reply
                  </label>
                  <span className="text-xs text-slate-500">
                    {selected.draftText.trim() !== selected.analysis.draft_reply.trim()
                      ? "Edited (will reset 20-rule count to 0)"
                      : "Unedited"}
                  </span>
                </div>
                <textarea
                  rows={8}
                  value={selected.draftText}
                  onChange={(e) => updateSelected({ draftText: e.target.value })}
                  className="w-full rounded-lg border border-slate-300 bg-slate-50 p-3 text-sm leading-relaxed text-slate-800 focus:border-blue-500 focus:bg-white focus:outline-none"
                />

                <div className="mt-4 flex flex-wrap gap-2">
                  <button
                    onClick={() => submitHumanAction("approved")}
                    disabled={savingAction || !selected.draftText.trim()}
                    className="rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    Approve &amp; Send (Simulated)
                  </button>
                  <button
                    onClick={() => submitHumanAction("edited_and_sent")}
                    disabled={savingAction || !selected.draftText.trim()}
                    className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    Edit &amp; Send (Simulated)
                  </button>
                  <button
                    onClick={() => submitHumanAction("rejected")}
                    disabled={savingAction}
                    className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
                  >
                    Reject
                  </button>
                  <button
                    onClick={() => submitHumanAction("sent_to_expert")}
                    disabled={savingAction}
                    className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-semibold text-slate-800 hover:bg-slate-50 disabled:opacity-50"
                  >
                    Send to Human Expert
                  </button>
                </div>
              </div>

              {/* Source Links */}
              <div>
                <h3 className="mb-2 text-sm font-semibold text-slate-700">
                  Source Links from Part 1 <code>/ask</code> ({selected.analysis.sources.length})
                </h3>
                {selected.analysis.sources.length > 0 ? (
                  <ul className="space-y-1 text-sm">
                    {selected.analysis.sources.map((src) => (
                      <li key={src.url}>
                        <a
                          href={src.url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-blue-700 hover:underline"
                        >
                          {src.title}
                        </a>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-slate-500">
                    No source links returned by Part 1.
                  </p>
                )}
              </div>
            </div>
          )}
        </section>
      </div>

      {/* SQLite Action History Table */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h3 className="mb-3 text-sm font-semibold text-slate-800">
          Saved Human &amp; Auto-Send Actions (SQLite: <code>data/inbox_agent.db</code>)
        </h3>
        {recentActions.length === 0 ? (
          <p className="text-xs text-slate-500">
            No actions recorded yet. Classify an email and choose Approve, Edit &amp; Send, Reject, or Send to Human Expert.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-2 pr-3">ID</th>
                  <th className="py-2 pr-3">Email</th>
                  <th className="py-2 pr-3">Type / Priority</th>
                  <th className="py-2 pr-3">Action</th>
                  <th className="py-2 pr-3">Edited?</th>
                  <th className="py-2 pr-3">Model / Prompt</th>
                  <th className="py-2">Time</th>
                </tr>
              </thead>
              <tbody>
                {recentActions.map((act) => (
                  <tr key={act.id} className="border-b border-slate-100">
                    <td className="py-2 pr-3">#{act.id}</td>
                    <td className="py-2 pr-3 font-medium text-slate-800">
                      {act.email_subject || act.email_id}
                    </td>
                    <td className="py-2 pr-3">
                      {act.email_type} ({act.priority})
                    </td>
                    <td className="py-2 pr-3">
                      <span className="rounded bg-slate-100 px-2 py-0.5 font-semibold">
                        {act.human_action}
                        {act.simulated_sent ? " [SIMULATED]" : ""}
                      </span>
                    </td>
                    <td className="py-2 pr-3">{act.edited_text ? "Yes (saved old+new)" : "No"}</td>
                    <td className="py-2 pr-3">
                      {act.provider}/{act.model_name} ({act.prompt_version})
                      {act.is_dummy ? " [DUMMY]" : ""}
                    </td>
                    <td className="py-2 text-slate-500">
                      {act.created_at.slice(0, 19).replace("T", " ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
