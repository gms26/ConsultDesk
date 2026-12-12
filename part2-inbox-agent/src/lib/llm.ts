import { getConfig, isRealKey } from "./config";

export type ProviderName = "claude" | "gemini" | "groq";

export interface LLMResponse {
  text: string;
  provider: ProviderName;
  model: string;
  is_dummy: boolean;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}

function estimateTokens(text: string): number {
  return text ? Math.max(1, Math.ceil(text.length / 4)) : 0;
}

async function fetchWith429Retry(url: string, init: RequestInit): Promise<Response> {
  let res = await fetch(url, init);
  for (let attempt = 0; attempt < 2 && res.status === 429; attempt += 1) {
    const bodyText = await res.text();
    const match = bodyText.match(/try again in\s+([0-9.]+)s/i);
    const waitMs = match
      ? Math.min(Math.max((Number(match[1]) + 1.5) * 1000, 3000), 25000)
      : 5000 * (attempt + 1);
    await new Promise((resolve) => setTimeout(resolve, waitMs));
    res = await fetch(url, init);
  }
  return res;
}

export async function generateText(params: {
  prompt: string;
  system: string;
  provider?: string;
  dummyFallback?: string;
}): Promise<LLMResponse> {
  const cfg = getConfig();
  const chosen = (params.provider || cfg.defaultProvider || "gemini")
    .trim()
    .toLowerCase() as ProviderName;

  const startedAt = performance.now();

  if (chosen === "claude") {
    if (!isRealKey(cfg.anthropicApiKey)) {
      const text =
        params.dummyFallback ||
        "[DUMMY CLAUDE RESPONSE - Add ANTHROPIC_API_KEY in .env to enable real Claude]";
      const input_tokens = estimateTokens(params.system + params.prompt);
      const output_tokens = estimateTokens(text);
      return {
        text,
        provider: "claude",
        model: cfg.claudeModel,
        is_dummy: true,
        duration_ms: Math.round(performance.now() - startedAt),
        input_tokens,
        output_tokens,
        total_tokens: input_tokens + output_tokens,
      };
    }

    // Real key is present: never silently fall back to dummy mode on failure.
    const res = await fetch("https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: {
        "x-api-key": cfg.anthropicApiKey,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
      },
      body: JSON.stringify({
        model: cfg.claudeModel,
        max_tokens: 1200,
        system: params.system,
        messages: [{ role: "user", content: params.prompt }],
      }),
    });

    if (!res.ok) {
      throw new Error(`Claude API error (${res.status}): ${await res.text()}`);
    }
    const data = (await res.json()) as {
      content?: Array<{ type: string; text?: string }>;
      usage?: { input_tokens?: number; output_tokens?: number };
    };
    const text = (data.content || [])
      .filter((b) => b.type === "text")
      .map((b) => b.text || "")
      .join("")
      .trim();

    const input_tokens = data.usage?.input_tokens ?? estimateTokens(params.system + params.prompt);
    const output_tokens = data.usage?.output_tokens ?? estimateTokens(text);

    return {
      text,
      provider: "claude",
      model: cfg.claudeModel,
      is_dummy: false,
      duration_ms: Math.round(performance.now() - startedAt),
      input_tokens,
      output_tokens,
      total_tokens: input_tokens + output_tokens,
    };
  }

  if (chosen === "gemini") {
    if (!isRealKey(cfg.geminiApiKey)) {
      throw new Error(
        "GEMINI_API_KEY is missing in .env. Please add it or switch to Groq / Claude (Dummy)."
      );
    }

    const url = `https://generativelanguage.googleapis.com/v1beta/models/${cfg.geminiModel}:generateContent`;
    const res = await fetchWith429Retry(url, {
      method: "POST",
      headers: {
        "x-goog-api-key": cfg.geminiApiKey,
        "content-type": "application/json",
      },
      body: JSON.stringify({
        systemInstruction: { parts: [{ text: params.system }] },
        contents: [{ role: "user", parts: [{ text: params.prompt }] }],
        generationConfig: { temperature: 0.2 },
      }),
    });

    if (!res.ok) {
      throw new Error(`Gemini API error (${res.status}): ${await res.text()}`);
    }
    const data = (await res.json()) as {
      candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
      usageMetadata?: {
        promptTokenCount?: number;
        candidatesTokenCount?: number;
        totalTokenCount?: number;
      };
    };
    const parts = data.candidates?.[0]?.content?.parts || [];
    const text = parts.map((p) => p.text || "").join("").trim();
    const input_tokens =
      data.usageMetadata?.promptTokenCount ?? estimateTokens(params.system + params.prompt);
    const output_tokens =
      data.usageMetadata?.candidatesTokenCount ?? estimateTokens(text);
    const total_tokens =
      data.usageMetadata?.totalTokenCount ?? input_tokens + output_tokens;

    return {
      text,
      provider: "gemini",
      model: cfg.geminiModel,
      is_dummy: false,
      duration_ms: Math.round(performance.now() - startedAt),
      input_tokens,
      output_tokens,
      total_tokens,
    };
  }

  if (chosen === "groq") {
    if (!isRealKey(cfg.groqApiKey)) {
      throw new Error(
        "GROQ_API_KEY is missing in .env. Please add it or switch to Gemini / Claude (Dummy)."
      );
    }

    const res = await fetchWith429Retry("https://api.groq.com/openai/v1/chat/completions", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${cfg.groqApiKey}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({
        model: cfg.groqModel,
        messages: [
          { role: "system", content: params.system },
          { role: "user", content: params.prompt },
        ],
        temperature: 0.2,
      }),
    });

    if (!res.ok) {
      throw new Error(`Groq API error (${res.status}): ${await res.text()}`);
    }
    const data = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      usage?: {
        prompt_tokens?: number;
        completion_tokens?: number;
        total_tokens?: number;
      };
    };
    const text = (data.choices?.[0]?.message?.content || "").trim();
    const input_tokens =
      data.usage?.prompt_tokens ?? estimateTokens(params.system + params.prompt);
    const output_tokens =
      data.usage?.completion_tokens ?? estimateTokens(text);
    const total_tokens =
      data.usage?.total_tokens ?? input_tokens + output_tokens;

    return {
      text,
      provider: "groq",
      model: cfg.groqModel,
      is_dummy: false,
      duration_ms: Math.round(performance.now() - startedAt),
      input_tokens,
      output_tokens,
      total_tokens,
    };
  }

  throw new Error(`Unsupported provider '${chosen}'. Use 'claude', 'gemini', or 'groq'.`);
}
