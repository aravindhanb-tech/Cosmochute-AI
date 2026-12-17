// Starts the real backend once for the run; returns the teardown.
import { spawn } from "node:child_process";
import { createWriteStream, existsSync, mkdirSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(here, "../../..");
export const LOG = path.join(here, "..", "test-results", "backend.log");

function python(): string {
  if (process.env.COSMO_PYTHON) return process.env.COSMO_PYTHON;
  for (const p of [".venv/Scripts/python.exe", ".venv/bin/python"]) if (existsSync(path.join(ROOT, p))) return path.join(ROOT, p);
  return process.platform === "win32" ? "python" : "python3";
}

export default async function globalSetup() {
  mkdirSync(path.dirname(LOG), { recursive: true });
  const log = createWriteStream(LOG);
  const port = process.env.COSMO_E2E_API_PORT ?? "18011";
  const web = `http://127.0.0.1:${process.env.COSMO_E2E_WEB_PORT ?? 1421}`;
  const proc = spawn(python(), [path.join(ROOT, "eval/live/backend_harness.py")], {
    cwd: ROOT,
    stdio: ["pipe", "pipe", "pipe"],
    env: { ...process.env, PYTHONUNBUFFERED: "1", COSMO_LIVE_PORT: port, COSMO_LIVE_SESSIONS: "24", FRONTEND_URL: "http://localhost:3000", COSMO_APP_ORIGINS: web },
  });
  proc.stderr.pipe(log);
  const info = await new Promise<{ ms_codes: string[] }>((resolve, reject) => {
    const t = setTimeout(() => reject(new Error("the backend did not start in 120 s")), 120_000);
    proc.on("exit", (c) => reject(new Error(`the backend exited (${c}); see ${LOG}`)));
    createInterface({ input: proc.stdout }).on("line", (line) => {
      log.write(line + "\n");
      if (line.startsWith("READY ")) {
        clearTimeout(t);
        resolve(JSON.parse(line.slice(6)));
      }
    });
  });
  process.env.COSMO_E2E_CODES = info.ms_codes.join(",");
  process.env.COSMO_E2E_LOG = LOG;
  return async () => {
    proc.stdin.end();
    await new Promise((r) => setTimeout(r, 500));
    proc.kill();
    log.end();
  };
}
