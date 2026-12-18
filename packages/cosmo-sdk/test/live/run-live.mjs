// npm run test:live: builds nothing, runs the live suite against a freshly started local backend (see sdk.live.test.mjs).
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.dirname(fileURLToPath(import.meta.url));
const r = spawnSync(process.execPath, ["--test", "--test-concurrency=1", "--test-reporter=spec", path.join(here, "sdk.live.test.mjs")], { stdio: "inherit" });
process.exit(r.status ?? 1);
