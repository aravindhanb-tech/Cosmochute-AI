// Debug desktop build for the desktop tests: the workspace screens point at the test backend's port (18012).
import { spawnSync } from "node:child_process";

const env = { ...process.env, VITE_COSMO_API_URL: process.env.VITE_COSMO_API_URL || "http://127.0.0.1:18012" };
const r = spawnSync("npx", ["tauri", "build", "--debug", "--no-bundle"], { stdio: "inherit", env, shell: true });
process.exit(r.status ?? 1);
