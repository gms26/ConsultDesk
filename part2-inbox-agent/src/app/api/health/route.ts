import { NextResponse } from "next/server";
import { getConfig, isRealKey } from "@/lib/config";

async function pingService(url: string): Promise<boolean> {
  try {
    const res = await fetch(`${url}/health`, { cache: "no-store" });
    return res.ok;
  } catch {
    return false;
  }
}

export async function GET() {
  const cfg = getConfig();
  const [part1Ok, part3Ok] = await Promise.all([
    pingService(cfg.part1Url),
    pingService(cfg.part3Url),
  ]);

  return NextResponse.json({
    services: {
      part1: { ok: part1Ok, url: cfg.part1Url, tech: "Python / FastAPI" },
      part2: { ok: true, tech: "TypeScript / Next.js" },
      part3: { ok: part3Ok, url: cfg.part3Url, tech: "Python / FastAPI" },
    },
    providers: {
      default_provider: cfg.defaultProvider,
      claude: {
        configured: isRealKey(cfg.anthropicApiKey),
        mode: isRealKey(cfg.anthropicApiKey) ? "real" : "dummy",
        model: cfg.claudeModel,
      },
      gemini: {
        configured: isRealKey(cfg.geminiApiKey),
        mode: isRealKey(cfg.geminiApiKey) ? "real" : "missing_key",
        model: cfg.geminiModel,
      },
      groq: {
        configured: isRealKey(cfg.groqApiKey),
        mode: isRealKey(cfg.groqApiKey) ? "real" : "missing_key",
        model: cfg.groqModel,
      },
    },
  });
}
