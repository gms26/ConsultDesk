"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import InboxReview from "@/components/InboxReview";
import type { Provider } from "@/lib/types";

type Tab = "brain" | "inbox" | "scope";

interface Source {
  title: string;
  url: string;
  snippet?: string;
  confidence?: number;
}

interface CallMetrics {
  provider: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  duration_ms: number;
  cost_estimate_usd: number;
  is_dummy: boolean;
}

interface HealthData {
  services: {
    part1: { ok: boolean; url: string; tech: string };
    part2: { ok: boolean; tech: string };
    part3: { ok: boolean; url: string; tech: string };
  };
  providers: {
    default_provider: string;
    claude: { configured: boolean; mode: string; model: string };
    gemini: { configured: boolean; mode: string; model: string };
    groq: { configured: boolean; mode: string; model: string };
  };
}

interface BrainResult {
  question: string;
  answer: string;
  sources: Source[];
  confidence?: number;
  needs_human?: boolean;
  human_task_id?: number | null;
  call_metrics?: CallMetrics | null;
  provider: string;
  model: string;
  is_dummy: boolean;
}

interface ScopeResult {
  client_name: string;
  search_query_sent_to_part1: string;
  summary: string;
  scope_items: Array<{ title: string; details: string }>;
  time_estimate: {
    total_hours?: number;
    timeline_weeks?: string;
    breakdown?: Array<{ phase: string; hours: number; notes: string }>;
  };
  proposal_markdown: string;
  sources: Source[];
  provider: string;
  model: string;
  is_dummy: boolean;
}

const SAMPLE_QUESTIONS = [
  "Can I send a mass email campaign using Brilliant Directories?",
  "How do I import categories via CSV file?",
  "How do I set up Stripe payment gateway for memberships?",
];

const SAMPLE_TRANSCRIPT = `Client: Alex (Metro Contractors Directory)
Consultant: Priya (ConsultDesk)

Priya: Thanks for joining, Alex. What are your main goals for your Brilliant Directories launch this month?
Alex: We already bought Brilliant Directories, and we want to launch a paid contractor directory in 3 weeks.
First, we need 3 membership plans with Stripe recurring billing and promo coupons.
Second, we have a CSV of 450 contractors and 80 categories that we need imported cleanly into the site.
Third, we want automated welcome emails and lead notification emails for contractors when homeowners submit a quote request.
Priya: Got it. Any custom design or custom forms needed?
Alex: Just adding two custom fields to the lead submission form (Project Budget and Zip Code) and connecting our custom domain with SSL.`;

export default function ConsultDeskPage() {
  const [activeTab, setActiveTab] = useState<Tab>("brain");
  const [provider, setProvider] = useState<Provider>("gemini");
  const [health, setHealth] = useState<HealthData | null>(null);

  // Part 1 state
  const [question, setQuestion] = useState(SAMPLE_QUESTIONS[0]);
  const [brainLoading, setBrainLoading] = useState(false);
  const [brainError, setBrainError] = useState("");
  const [brainResult, setBrainResult] = useState<BrainResult | null>(null);

  // Part 3 state
  const [clientName, setClientName] = useState("Metro Contractors Directory");
  const [transcript, setTranscript] = useState(SAMPLE_TRANSCRIPT);
  const [scopeLoading, setScopeLoading] = useState(false);
  const [scopeError, setScopeError] = useState("");
  const [scopeResult, setScopeResult] = useState<ScopeResult | null>(null);
  const [copiedProposal, setCopiedProposal] = useState(false);

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json())
      .then((data: HealthData) => {
        setHealth(data);
        const def = data.providers?.default_provider;
        if (def === "claude" || def === "gemini" || def === "groq") {
          setProvider(def);
        }
      })
      .catch(() => {});
  }, []);

  const claudeIsDummy = !health?.providers?.claude?.configured;

  async function runBrain() {
    setBrainLoading(true);
    setBrainError("");
    try {
      const res = await fetch("/api/brain", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question, provider }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Part 1 request failed");
      setBrainResult(data);
    } catch (e) {
      setBrainError(e instanceof Error ? e.message : "Error querying Knowledge Brain");
    } finally {
      setBrainLoading(false);
    }
  }

  async function runScope() {
    setScopeLoading(true);
    setScopeError("");
    setCopiedProposal(false);
    try {
      const res = await fetch("/api/scope", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          client_name: clientName,
          transcript,
          provider,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Part 3 request failed");
      setScopeResult(data);
    } catch (e) {
      setScopeError(e instanceof Error ? e.message : "Error generating scope");
    } finally {
      setScopeLoading(false);
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Header */}
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">
              ConsultDesk
            </h1>
            <p className="text-sm text-slate-500">
              Brilliant Directories Consulting Suite — Connected 3-Part Architecture
            </p>
          </div>

          {/* Global Provider Selector */}
          <div className="flex items-center gap-3">
            <label className="text-sm font-medium text-slate-600" htmlFor="provider-select">
              AI Model:
            </label>
            <select
              id="provider-select"
              value={provider}
              onChange={(e) => setProvider(e.target.value as Provider)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 shadow-sm focus:border-blue-500 focus:outline-none"
            >
              <option value="claude">
                Claude {claudeIsDummy ? "(DUMMY / Mock - No Credits)" : "(Live)"}
              </option>
              <option value="gemini">
                Gemini {health?.providers?.gemini?.configured ? "(Real - Ready)" : "(Real - Needs Key)"}
              </option>
              <option value="groq">
                Groq {health?.providers?.groq?.configured ? "(Real - Ready)" : "(Real - Needs Key)"}
              </option>
            </select>
          </div>
        </div>

        {/* Service Connection Strip */}
        <div className="border-t border-slate-100 bg-slate-50/70">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-2 text-xs text-slate-600">
            <div className="flex flex-wrap items-center gap-4">
              <span className="flex items-center gap-1.5">
                <span
                  className={`h-2 w-2 rounded-full ${
                    health?.services?.part1?.ok ? "bg-emerald-500" : "bg-rose-500"
                  }`}
                />
                <strong>Part 1:</strong> Knowledge Brain (Python / FastAPI)
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-emerald-500" />
                <strong>Part 2:</strong> Inbox Agent (TypeScript / Next.js → calls Part 1)
              </span>
              <span className="flex items-center gap-1.5">
                <span
                  className={`h-2 w-2 rounded-full ${
                    health?.services?.part3?.ok ? "bg-emerald-500" : "bg-rose-500"
                  }`}
                />
                <strong>Part 3:</strong> Meeting to Scope (Python / FastAPI → calls Part 1)
              </span>
            </div>
            <span className="text-slate-400">
              Source: support.brilliantdirectories.com/support/sitemap.xml
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-6 py-6">
        {/* Dummy Claude Notice */}
        {provider === "claude" && claudeIsDummy && (
          <div className="mb-5 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            <strong>DUMMY CLAUDE MODE ACTIVE:</strong>{" "}
            <code>ANTHROPIC_API_KEY</code> is empty in <code>.env</code>, so Claude
            responses are clearly marked mock/dummy. Add your Claude key in{" "}
            <code>.env</code> later to switch to real Claude with zero code changes,
            or pick <strong>Gemini</strong> / <strong>Groq</strong> above for real AI output.
          </div>
        )}

        {/* Navigation Tabs */}
        <div className="mb-6 flex flex-wrap gap-2 border-b border-slate-200 pb-3">
          <button
            onClick={() => setActiveTab("brain")}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${
              activeTab === "brain"
                ? "bg-blue-600 text-white shadow-sm"
                : "bg-white text-slate-700 hover:bg-slate-100 border border-slate-200"
            }`}
          >
            1. Knowledge Brain
          </button>
          <button
            onClick={() => setActiveTab("inbox")}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${
              activeTab === "inbox"
                ? "bg-blue-600 text-white shadow-sm"
                : "bg-white text-slate-700 hover:bg-slate-100 border border-slate-200"
            }`}
          >
            2. Inbox Agent
          </button>
          <button
            onClick={() => setActiveTab("scope")}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${
              activeTab === "scope"
                ? "bg-blue-600 text-white shadow-sm"
                : "bg-white text-slate-700 hover:bg-slate-100 border border-slate-200"
            }`}
          >
            3. Meeting to Scope
          </button>
          <Link
            href="/inbox"
            className="ml-auto rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100"
          >
            Open Standalone Inbox Review (/inbox) →
          </Link>
        </div>

        {/* ================= PART 1: KNOWLEDGE BRAIN ================= */}
        {activeTab === "brain" && (
          <div className="space-y-6">
            <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold">
                    Part 1: Brilliant Directories Knowledge Brain
                  </h2>
                  <p className="text-sm text-slate-500">
                    Python + FastAPI service indexing the Brilliant Directories help center sitemap and answering with source links.
                  </p>
                </div>
                <span className="rounded-full bg-blue-50 px-3 py-1 text-xs font-medium text-blue-700">
                  Python / FastAPI
                </span>
              </div>

              <div className="mb-3 flex flex-wrap gap-2">
                {SAMPLE_QUESTIONS.map((q) => (
                  <button
                    key={q}
                    onClick={() => setQuestion(q)}
                    className="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-100"
                  >
                    {q}
                  </button>
                ))}
              </div>

              <div className="flex flex-col gap-3 sm:flex-row">
                <input
                  type="text"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && runBrain()}
                  placeholder="Ask anything about Brilliant Directories..."
                  className="flex-1 rounded-lg border border-slate-300 px-4 py-2.5 text-sm focus:border-blue-500 focus:outline-none"
                />
                <button
                  onClick={runBrain}
                  disabled={brainLoading}
                  className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {brainLoading ? "Searching & Answering..." : "Ask Knowledge Brain"}
                </button>
              </div>

              {brainError && (
                <div className="mt-4 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
                  {brainError}
                </div>
              )}
            </section>

            {brainResult && (
              <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm space-y-5">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                  <div className="flex items-center gap-2">
                    <h3 className="font-semibold text-slate-900">Answer</h3>
                    {typeof brainResult.confidence === "number" && (
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                          brainResult.needs_human
                            ? "bg-rose-100 text-rose-800"
                            : "bg-emerald-100 text-emerald-800"
                        }`}
                      >
                        Confidence: {Math.round(brainResult.confidence * 100)}%
                      </span>
                    )}
                    {brainResult.needs_human && (
                      <span className="rounded-full bg-rose-100 px-2.5 py-0.5 text-xs font-semibold text-rose-800">
                        Human Task #{brainResult.human_task_id} Created
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2 text-xs">
                    {brainResult.is_dummy && (
                      <span className="rounded-full bg-amber-100 px-2.5 py-0.5 font-semibold text-amber-800">
                        DUMMY CLAUDE
                      </span>
                    )}
                    <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-700">
                      {brainResult.provider} ({brainResult.model})
                    </span>
                    {brainResult.call_metrics && (
                      <span className="text-slate-500">
                        {brainResult.call_metrics.total_tokens} tok •{" "}
                        {brainResult.call_metrics.duration_ms}ms • $
                        {brainResult.call_metrics.cost_estimate_usd}
                      </span>
                    )}
                  </div>
                </div>

                <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
                  {brainResult.answer}
                </div>

                <div>
                  <h4 className="mb-2 text-sm font-semibold text-slate-700">
                    Help Center Source Links ({brainResult.sources.length})
                  </h4>
                  <div className="grid gap-3 md:grid-cols-2">
                    {brainResult.sources.map((src) => (
                      <a
                        key={src.url}
                        href={src.url}
                        target="_blank"
                        rel="noreferrer"
                        className="block rounded-lg border border-slate-200 bg-slate-50 p-3 hover:border-blue-400 hover:bg-blue-50/40"
                      >
                        <div className="text-sm font-medium text-blue-700 underline-offset-2 hover:underline">
                          {src.title}
                        </div>
                        {src.snippet && (
                          <p className="mt-1 line-clamp-2 text-xs text-slate-600">
                            {src.snippet}
                          </p>
                        )}
                        <div className="mt-1 truncate text-[11px] text-slate-400">
                          {src.url}
                        </div>
                      </a>
                    ))}
                  </div>
                </div>
              </section>
            )}
          </div>
        )}

        {/* ================= PART 2: INBOX AGENT ================= */}
        {activeTab === "inbox" && <InboxReview provider={provider} />}

        {/* ================= PART 3: MEETING TO SCOPE ================= */}
        {activeTab === "scope" && (
          <div className="space-y-6">
            <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold">Part 3: Meeting to Scope</h2>
                  <p className="text-sm text-slate-500">
                    Reads meeting transcript, queries Part 1 API for BD capabilities, and outputs Scope, Time Estimate & Proposal.
                  </p>
                </div>
                <span className="rounded-full bg-purple-50 px-3 py-1 text-xs font-medium text-purple-700">
                  Python / FastAPI → Part 1 API
                </span>
              </div>

              <div className="mb-3">
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  Client / Project Name
                </label>
                <input
                  type="text"
                  value={clientName}
                  onChange={(e) => setClientName(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-blue-500 focus:outline-none sm:max-w-md"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">
                  Meeting Transcript
                </label>
                <textarea
                  rows={8}
                  value={transcript}
                  onChange={(e) => setTranscript(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs leading-relaxed focus:border-blue-500 focus:outline-none"
                />
              </div>

              <div className="mt-4 flex justify-end">
                <button
                  onClick={runScope}
                  disabled={scopeLoading}
                  className="rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  {scopeLoading
                    ? "Generating Scope & Proposal..."
                    : "Generate Scope, Estimate & Proposal"}
                </button>
              </div>

              {scopeError && (
                <div className="mt-4 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
                  {scopeError}
                </div>
              )}
            </section>

            {scopeResult && (
              <section className="space-y-5 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                  <div>
                    <h3 className="font-semibold text-slate-900">
                      {scopeResult.client_name} — Scope & Estimate
                    </h3>
                    <p className="text-xs text-slate-500">
                      Part 1 Query: <code>{scopeResult.search_query_sent_to_part1}</code>
                    </p>
                  </div>
                  <div className="flex items-center gap-2 text-xs">
                    {scopeResult.is_dummy && (
                      <span className="rounded-full bg-amber-100 px-2.5 py-0.5 font-semibold text-amber-800">
                        DUMMY CLAUDE
                      </span>
                    )}
                    <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-slate-700">
                      {scopeResult.provider} ({scopeResult.model})
                    </span>
                  </div>
                </div>

                <p className="text-sm text-slate-700">{scopeResult.summary}</p>

                {/* Scope + Estimate grid */}
                <div className="grid gap-5 md:grid-cols-2">
                  <div className="rounded-lg border border-slate-200 p-4">
                    <h4 className="mb-3 text-sm font-semibold text-slate-800">
                      Project Scope
                    </h4>
                    <ul className="space-y-3">
                      {scopeResult.scope_items.map((item, idx) => (
                        <li key={idx} className="text-sm">
                          <div className="font-medium text-slate-900">{item.title}</div>
                          <div className="text-xs text-slate-600">{item.details}</div>
                        </li>
                      ))}
                    </ul>
                  </div>

                  <div className="rounded-lg border border-slate-200 p-4">
                    <div className="mb-3 flex items-center justify-between">
                      <h4 className="text-sm font-semibold text-slate-800">
                        Time Estimate
                      </h4>
                      <span className="rounded-full bg-blue-50 px-2.5 py-0.5 text-xs font-semibold text-blue-700">
                        {scopeResult.time_estimate?.total_hours ?? 0} hrs •{" "}
                        {scopeResult.time_estimate?.timeline_weeks ?? "TBD"}
                      </span>
                    </div>
                    <ul className="space-y-2.5">
                      {(scopeResult.time_estimate?.breakdown || []).map((b, idx) => (
                        <li
                          key={idx}
                          className="flex items-start justify-between gap-3 border-b border-slate-100 pb-2 text-sm last:border-none"
                        >
                          <div>
                            <div className="font-medium text-slate-900">{b.phase}</div>
                            <div className="text-xs text-slate-500">{b.notes}</div>
                          </div>
                          <span className="shrink-0 font-semibold text-slate-700">
                            {b.hours}h
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>

                {/* Proposal Markdown */}
                <div>
                  <div className="mb-2 flex items-center justify-between">
                    <h4 className="text-sm font-semibold text-slate-800">
                      Client Proposal
                    </h4>
                    <button
                      onClick={() => {
                        navigator.clipboard.writeText(scopeResult.proposal_markdown);
                        setCopiedProposal(true);
                      }}
                      className="rounded-md border border-slate-200 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      {copiedProposal ? "Copied!" : "Copy Proposal Markdown"}
                    </button>
                  </div>
                  <pre className="whitespace-pre-wrap rounded-lg border border-slate-200 bg-slate-50 p-4 font-sans text-sm leading-relaxed text-slate-800">
                    {scopeResult.proposal_markdown}
                  </pre>
                </div>

                {/* BD References */}
                <div>
                  <h4 className="mb-2 text-sm font-semibold text-slate-700">
                    Brilliant Directories References (via Part 1 API)
                  </h4>
                  <ul className="space-y-1 text-sm">
                    {scopeResult.sources.map((src) => (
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
                </div>
              </section>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
