import fs from "node:fs";
import path from "node:path";
import { NextResponse } from "next/server";
import { getAllTypeStats, listRecentActions } from "@/lib/db";
import type { CustomerEmail } from "@/lib/types";

const EMAILS_FILE = path.resolve(process.cwd(), "data", "emails.json");

export async function GET() {
  let emails: CustomerEmail[] = [];
  let loadError = "";

  try {
    if (fs.existsSync(EMAILS_FILE)) {
      const raw = fs.readFileSync(EMAILS_FILE, "utf8");
      const parsed = JSON.parse(raw) as unknown;
      if (Array.isArray(parsed)) {
        emails = parsed.filter(
          (item): item is CustomerEmail =>
            typeof item === "object" &&
            item !== null &&
            typeof (item as CustomerEmail).id === "string" &&
            typeof (item as CustomerEmail).body === "string"
        );
      }
    }
  } catch (err) {
    loadError = err instanceof Error ? err.message : "Failed to read data/emails.json";
  }

  return NextResponse.json({
    emails,
    load_error: loadError,
    type_stats: getAllTypeStats(),
    recent_actions: listRecentActions(20),
  });
}
