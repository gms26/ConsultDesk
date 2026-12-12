"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import InboxReview from "@/components/InboxReview";
import type { Provider } from "@/lib/types";

interface HealthPayload {
  services: {
    part1: { ok: boolean; url: string };
  };
  providers: {
    default_provider: string;
    claude: { configured: boolean };
    gemini: { configured: boolean };
    groq: { configured: boolean };
  };
}

export default function InboxReviewPage() {
  const [provider, setProvider] = useState<Provider>("gemini");
  const [health, setHealth] = useState<HealthPayload | null>(null);

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json())
      .then((data: HealthPayload) => {
        setHealth(data);
        const def = data.providers?.default_provider;
        if (def === "claude" || def === "gemini" || def === "groq") {
          setProvider(def);
        }
      })
      .catch(() => {});
  }, []);

  const claudeIsDummy = !health?.providers?.claude?.configured;

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <div>
            <div className="flex items-center gap-3">
              <h1 className="text-xl font-bold text-slate-900">
                ConsultDesk — Part 2: Inbox Review
              </h1>
              <span
                className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  health?.services?.part1?.ok
                    ? "bg-emerald-100 text-emerald-800"
                    : "bg-rose-100 text-rose-800"
                }`}
              >
                Part 1 /ask: {health?.services?.part1?.ok ? "Connected" : "Offline"}
              </span>
            </div>
            <p className="text-xs text-slate-500">
              TypeScript Strict + Next.js • Product facts fetched only from Part 1 API
            </p>
          </div>

          <div className="flex items-center gap-3">
            <Link
              href="/"
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              ← All 3 Parts
            </Link>
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as Provider)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800"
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
      </header>

      <main className="mx-auto max-w-6xl px-6 py-6">
        {provider === "claude" && claudeIsDummy && (
          <div className="mb-5 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            <strong>DUMMY / MOCK CLAUDE MODE:</strong>{" "}
            <code>ANTHROPIC_API_KEY</code> is empty in <code>.env</code>. Add your key in{" "}
            <code>.env</code> later for real Claude, or switch to <strong>Gemini</strong> /{" "}
            <strong>Groq</strong> for real work.
          </div>
        )}

        <InboxReview provider={provider} />
      </main>
    </div>
  );
}
