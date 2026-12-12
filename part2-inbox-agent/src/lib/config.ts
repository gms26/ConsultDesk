import fs from "node:fs";
import path from "node:path";

const DUMMY_MARKERS = new Set(["", "dummy", "mock", "none", "your-key-here"]);

let rootEnvLoaded = false;

/**
 * Load variables from root ../.env if not already present in process.env.
 * Keeps all API keys in a single root .env file.
 */
function ensureRootEnvLoaded(): void {
  if (rootEnvLoaded) return;
  rootEnvLoaded = true;

  const envPath = path.resolve(process.cwd(), "..", ".env");
  if (!fs.existsSync(envPath)) return;

  const lines = fs.readFileSync(envPath, "utf8").split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eqIndex = line.indexOf("=");
    if (eqIndex === -1) continue;
    const key = line.slice(0, eqIndex).trim();
    const val = line.slice(eqIndex + 1).trim().replace(/^["']|["']$/g, "");
    if (!process.env[key]) {
      process.env[key] = val;
    }
  }
}

export function isRealKey(value?: string): boolean {
  if (!value) return false;
  return !DUMMY_MARKERS.has(value.trim().toLowerCase());
}

export function getConfig() {
  ensureRootEnvLoaded();
  return {
    defaultProvider: (process.env.DEFAULT_PROVIDER || "gemini").toLowerCase(),
    part1Url: (process.env.PART1_URL || "http://localhost:8001").replace(/\/$/, ""),
    part3Url: (process.env.PART3_URL || "http://localhost:8003").replace(/\/$/, ""),
    anthropicApiKey: (process.env.ANTHROPIC_API_KEY || "").trim(),
    claudeModel: process.env.CLAUDE_MODEL || "claude-sonnet-4-20250514",
    geminiApiKey: (process.env.GEMINI_API_KEY || "").trim(),
    geminiModel: process.env.GEMINI_MODEL || "gemini-3.5-flash-lite",
    groqApiKey: (process.env.GROQ_API_KEY || "").trim(),
    groqModel: process.env.GROQ_MODEL || "openai/gpt-oss-20b",
  };
}
