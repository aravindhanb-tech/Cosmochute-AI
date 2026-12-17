// The desktop app hosting the full Cosmo Assistant (default mode): it starts whatever isn't running (backend, web UI)
// without Docker, opens the complete web UI in its window, keeps the web UI's session in the Windows keychain (the
// window's web storage is private and never written to disk), brings itself forward on Alt+Space, and stops only
// what it started when it closes.
//
// The backend here is eval/live/backend_harness.py (the real Cosmo server with strict sign-in, Microsoft's part
// simulated), so the run touches neither the real Microsoft tenant nor the data of a backend you already run.
// Ports 18031/3031 and 18032/3032 are used so a running Cosmo (8010/3000) is left alone.
// Run: `npm run test:desktop` (after `npm run desktop:test-build`; see README).
import { after, describe, test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { existsSync, readdirSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const APP = path.resolve(here, "..");
const ROOT = path.resolve(APP, "../..");
const EXE = process.env.COSMO_DESKTOP_EXE ?? path.join(APP, "src-tauri/target/debug/cosmo-workspace.exe");
const KEYCHAIN = `cosmo-full-e2e-${process.pid}`;
const ELEMENT = "element-6066-11e4-a52e-4f735466cecf";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function msedgedriver() {
  if (process.env.COSMO_MSEDGEDRIVER) return process.env.COSMO_MSEDGEDRIVER;
  const tools = path.join(APP, ".tools");
  for (const d of existsSync(tools) ? readdirSync(tools) : []) if (existsSync(path.join(tools, d, "msedgedriver.exe"))) return path.join(tools, d, "msedgedriver.exe");
  throw new Error("msedgedriver.exe not found under apps/workspace/.tools/ (or set COSMO_MSEDGEDRIVER)");
}
const python = () => [".venv/Scripts/python.exe", ".venv/bin/python"].map((p) => path.join(ROOT, p)).find(existsSync) ?? "python";
const ps = (script) => execFileSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], { encoding: "utf8" }).trim();
const webSessionEntries = () =>
  execFileSync("cmdkey.exe", ["/list"], { encoding: "utf8" }).split(/\r?\n/).filter((l) => l.includes(KEYCHAIN) && l.includes("web-session")).length;
const portOpen = (port) =>
  new Promise((r) => {
    const s = net.connect({ host: "127.0.0.1", port }, () => (s.destroy(), r(true)));
    s.on("error", () => r(false));
    s.setTimeout(1000, () => (s.destroy(), r(false)));
  });
async function until(fn, ms, what) {
  const end = Date.now() + ms;
  let last;
  while (Date.now() < end) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) {
      last = e;
    }
    await sleep(250);
  }
  throw new Error(`timed out waiting for ${what}${last ? ` (${last.message})` : ""}`);
}

/** The desktop app launched through tauri-driver with `env`; returns a tiny W3C WebDriver client. */
async function launch(env) {
  const port = await new Promise((r) => {
    const s = net.createServer().listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => r(port));
    });
  });
  const driver = spawn(path.join(os.homedir(), ".cargo/bin/tauri-driver.exe"), ["--port", String(port), "--native-driver", msedgedriver()], {
    stdio: "ignore",
    env: { ...process.env, COSMO_KEYCHAIN_SERVICE: KEYCHAIN, COSMO_HOME: ROOT, ...env },
  });
  const base = `http://127.0.0.1:${port}`;
  const wd = async (method, p, body) => {
    const res = await fetch(base + p, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(`${method} ${p}: ${json?.value?.message ?? res.status}`);
    return json.value;
  };
  await until(() => fetch(base + "/status").then((r) => r.ok, () => false), 20000, "tauri-driver");
  const { sessionId } = await wd("POST", "/session", { capabilities: { alwaysMatch: { "tauri:options": { application: EXE } } } });
  const s = (p) => `/session/${sessionId}${p}`;
  const app = {
    exec: (script, ...args) => wd("POST", s("/execute/sync"), { script, args }),
    text: () => app.exec("return document.body ? document.body.textContent : ''"),
    async button(text, ms = 30000) {
      const xp = `//button[contains(normalize-space(.), ${JSON.stringify(text)})]`;
      return until(async () => (await wd("POST", s("/elements"), { using: "xpath", value: xp }))[0]?.[ELEMENT], ms, `button "${text}"`);
    },
    click: (el) => wd("POST", s(`/element/${el}/click`), {}),
    screenshot: () => wd("GET", s("/screenshot")),
    async close() {
      await wd("DELETE", s("")).catch(() => undefined);
      driver.kill();
    },
  };
  return app;
}

async function signedIn(app) {
  try {
    await until(async () => (await app.text()).includes("Live Tester"), 60000, "signed in to the web UI");
  } catch (e) {
    const where = await app.exec("return location.href").catch(() => "?");
    if (process.env.COSMO_E2E_SHOTS) {
      const { writeFileSync } = await import("node:fs");
      writeFileSync(path.join(process.env.COSMO_E2E_SHOTS, `signin-${Date.now()}.png`), Buffer.from(await app.screenshot(), "base64"));
    }
    throw new Error(`${e.message}; the window shows ${where}: ${(await app.text().catch(() => "")).slice(0, 400)}`);
  }
}

const backends = [];
after(() => {
  for (const b of backends) b.stdin.end();
  for (const line of execFileSync("cmdkey.exe", ["/list"], { encoding: "utf8" }).split(/\r?\n/))
    if (line.includes(KEYCHAIN)) {
      const target = line.split("target=")[1]?.trim();
      if (target) execFileSync("cmdkey.exe", [`/delete:${target}`], { stdio: "ignore" });
    }
});

describe("Cosmo Assistant desktop app hosting the full OS", () => {
  test("with nothing running, it starts the backend and the web UI itself, opens the web UI, and stops them on close", async () => {
    const [api, web] = [18031, 3031];
    assert.equal(await portOpen(api), false, `port ${api} is free before the test`);
    assert.equal(await portOpen(web), false, `port ${web} is free before the test`);
    const app = await launch({
      COSMO_BACKEND_PORT: String(api),
      COSMO_WEB_PORT: String(web),
      COSMO_BACKEND_SCRIPT: "eval/live/backend_harness.py", // the test backend in place of app.py
      COSMO_LIVE_PORT: String(api),
      COSMO_LIVE_AUTO_SIGNIN: "1",
    });
    try {
      // the start screen shows while things start (or the web UI already, if that was quicker)
      await until(async () => /Starting Cosmo Assistant/.test(await app.text()) || (await app.exec("return location.origin")) === `http://localhost:${web}`, 15000, "the start screen");
      await until(async () => (await app.exec("return location.origin")) === `http://localhost:${web}`, 240000, "the web UI in the window");
      assert.ok(await portOpen(api), "the backend it started is running");
      await app.click(await app.button("Sign in with Microsoft"));
      await signedIn(app);
      await until(() => webSessionEntries() >= 2, 10000, "the web UI session in the keychain");
    } finally {
      await app.close();
    }
    await until(async () => !(await portOpen(api)) && !(await portOpen(web)), 20000, "the backend and web UI it started to stop");
  });

  test("it reuses a backend that is already running, keeps you signed in across restarts, answers Alt+Space, and signing out clears the keychain", async () => {
    const [api, web] = [18032, 3032];
    for (const line of execFileSync("cmdkey.exe", ["/list"], { encoding: "utf8" }).split(/\r?\n/))
      if (line.includes(KEYCHAIN)) execFileSync("cmdkey.exe", [`/delete:${line.split("target=")[1].trim()}`], { stdio: "ignore" });
    // a backend someone else started (as docker compose or run.ps1 would)
    const backend = spawn(python(), [path.join(ROOT, "eval/live/backend_harness.py")], {
      cwd: ROOT,
      stdio: ["pipe", "pipe", "ignore"],
      env: { ...process.env, PYTHONUNBUFFERED: "1", COSMO_LIVE_PORT: String(api), COSMO_LIVE_AUTO_SIGNIN: "1", FRONTEND_URL: `http://localhost:${web}` },
    });
    backends.push(backend);
    await new Promise((resolve, reject) => {
      backend.on("exit", (c) => reject(new Error(`backend exited (${c})`)));
      createInterface({ input: backend.stdout }).on("line", (l) => l.startsWith("READY ") && resolve());
    });
    const env = { COSMO_BACKEND_PORT: String(api), COSMO_WEB_PORT: String(web) };

    let app = await launch(env);
    try {
      await until(async () => (await app.exec("return location.origin")) === `http://localhost:${web}`, 240000, "the web UI in the window");
      await app.click(await app.button("Sign in with Microsoft"));
      await signedIn(app);
      await until(() => webSessionEntries() >= 2, 10000, "the web UI session in the keychain");
    } finally {
      await app.close();
    }
    await until(async () => !(await portOpen(web)), 20000, "the web UI it started to stop");
    assert.ok(await portOpen(api), "the backend it didn't start is left running");
    assert.ok(webSessionEntries() >= 2, "the session stays in the keychain after closing");

    app = await launch(env);
    try {
      await until(async () => (await app.exec("return location.origin")) === `http://localhost:${web}`, 240000, "the web UI in the window");
      await signedIn(app); // straight back in: restored from the keychain, no sign-in click
      assert.equal(await app.exec("return localStorage.getItem('cosmo-token') !== null"), true);

      // Alt+Space anywhere in Windows brings the minimized window back
      const api32 = `Add-Type @"
using System; using System.Runtime.InteropServices;
public static class W {
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
}
"@`;
      const handle = ps(`(Get-Process cosmo-workspace | Where-Object { $_.MainWindowTitle -eq "Cosmo Assistant" } | Select-Object -First 1).MainWindowHandle`);
      assert.match(handle, /^\d+$/, "found the Cosmo Assistant window");
      const iconic = () => ps(`${api32}; [W]::IsIconic([IntPtr]${handle})`);
      ps(`${api32}; [W]::ShowWindow([IntPtr]${handle}, 6) | Out-Null`);
      await until(() => iconic() === "True", 5000, "window minimized");
      ps(`${api32}; [W]::keybd_event(0x12,0,0,[UIntPtr]::Zero); [W]::keybd_event(0x20,0,0,[UIntPtr]::Zero); Start-Sleep -Milliseconds 80; [W]::keybd_event(0x20,0,2,[UIntPtr]::Zero); [W]::keybd_event(0x12,0,2,[UIntPtr]::Zero)`);
      await until(() => iconic() === "False", 8000, "window restored by Alt+Space");

      // sign out from the web UI's account menu
      await app.click(await app.button("Live Tester"));
      await app.click(await app.button("Sign out"));
      await app.button("Sign in with Microsoft");
      await until(() => webSessionEntries() === 0, 10000, "the keychain cleared on sign-out");
    } finally {
      await app.close();
    }
  });
});
