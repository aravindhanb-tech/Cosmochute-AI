// Desktop end-to-end tests: the real Cosmo Workspace window (Tauri v2 + WebView2) driven over WebDriver
// (tauri-driver -> msedgedriver), against the real Cosmo backend (eval/live/backend_harness.py: strict sign-in,
// Cedar + OpenFGA, kernel, durable approvals, SSE; no Docker, no model calls). What WebDriver can't see is checked
// through Windows itself: the global Alt+Space shortcut (minimize, press system-wide keys, see the window come back with
// the command bar) and the session in Windows Credential Manager (cmdkey), including across an app restart.
//
// Prerequisites (see README): `npm run desktop:test-build`, tauri-driver (cargo install tauri-driver --locked) and
// msedgedriver matching WebView2 in .tools/ (or COSMO_MSEDGEDRIVER). Run: `npm run test:desktop`.
import { after, before, describe, test } from "node:test";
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
const API_PORT = Number(process.env.COSMO_DESKTOP_API_PORT ?? 18012); // the test build is pointed at this port
const EXE = process.env.COSMO_DESKTOP_EXE ?? path.join(APP, "src-tauri/target/debug/cosmo-workspace.exe");
const KEYCHAIN = `cosmo-workspace-e2e-${process.pid}`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findDriver() {
  if (process.env.COSMO_MSEDGEDRIVER) return process.env.COSMO_MSEDGEDRIVER;
  const tools = path.join(APP, ".tools");
  for (const d of existsSync(tools) ? readdirSync(tools) : []) {
    const p = path.join(tools, d, "msedgedriver.exe");
    if (existsSync(p)) return p;
  }
  throw new Error("msedgedriver.exe not found: put it under apps/workspace/.tools/<folder>/ or set COSMO_MSEDGEDRIVER");
}
function python() {
  for (const p of [".venv/Scripts/python.exe", ".venv/bin/python"]) if (existsSync(path.join(ROOT, p))) return path.join(ROOT, p);
  return "python";
}
const freePort = () =>
  new Promise((r) => {
    const s = net.createServer().listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => r(port));
    });
  });
function ps(script) {
  return execFileSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], { encoding: "utf8" }).trim();
}
const keychainEntries = () =>
  execFileSync("cmdkey.exe", ["/list"], { encoding: "utf8" })
    .split(/\r?\n/)
    .filter((l) => l.includes(KEYCHAIN)).length;

// ---------------------------------------------------------------- minimal W3C WebDriver client
const ELEMENT = "element-6066-11e4-a52e-4f735466cecf";
let driverUrl = "";
let sid = "";
async function wd(method, p, body) {
  const res = await fetch(`${driverUrl}${p}`, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(`${method} ${p}: ${json?.value?.message ?? res.status}`);
  return json.value;
}
const s = (p) => `/session/${sid}${p}`;
const exec = (script, ...args) => wd("POST", s("/execute/sync"), { script, args });
async function until(fn, ms = 20000, what = "condition") {
  const end = Date.now() + ms;
  let last;
  while (Date.now() < end) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) {
      last = e;
    }
    await sleep(150);
  }
  throw new Error(`timed out waiting for ${what}${last ? ` (${last.message})` : ""}`);
}
async function find(css, ms) {
  return until(async () => (await wd("POST", s("/elements"), { using: "css selector", value: css }))[0]?.[ELEMENT], ms, css);
}
/** A button or link by its accessible text (aria-label or visible text). */
async function byText(text, tag = "button", ms) {
  const xp = `//${tag}[normalize-space(.)=${JSON.stringify(text)} or @aria-label=${JSON.stringify(text)}]`;
  return until(async () => (await wd("POST", s("/elements"), { using: "xpath", value: xp }))[0]?.[ELEMENT], ms, `${tag} "${text}"`);
}
const click = (el) => wd("POST", s(`/element/${el}/click`), {});
const typeInto = (el, text) => wd("POST", s(`/element/${el}/value`), { text });
const textOf = (el) => wd("GET", s(`/element/${el}/text`));
const bodyText = () => exec("return document.body.textContent");
async function keys(...chord) {
  const down = chord.map((k) => ({ type: "keyDown", value: k }));
  const up = [...chord].reverse().map((k) => ({ type: "keyUp", value: k }));
  await wd("POST", s("/actions"), { actions: [{ type: "key", id: "kb", actions: [...down, ...up] }] });
  await wd("DELETE", s("/actions"));
}
const CTRL = "";
const ENTER = "";
const ESC = "";

async function newSession() {
  const v = await wd("POST", "/session", { capabilities: { alwaysMatch: { browserName: "wry", "tauri:options": { application: EXE } } } });
  sid = v.sessionId;
  await until(async () => (await exec("return document.readyState")) === "complete", 30000, "app loaded");
}
async function endSession() {
  if (sid) await wd("DELETE", `/session/${sid}`).catch(() => undefined);
  sid = "";
}
const turnCount = () => exec("return document.querySelectorAll('article.turn').length");
/** Wait for turn number `n` (1-based) to finish; returns its text (visible text + raw text, CSS case-proof). */
async function turnDone(n) {
  return until(
    async () => exec("const t=document.querySelectorAll('article.turn')[arguments[0]-1]; return t && t.dataset.turnState==='done' ? t.innerText + '\\n' + t.textContent : null", n),
    60000,
    `turn ${n} done`,
  );
}
async function lastTurnDone() {
  return turnDone(await turnCount());
}
async function ask(text) {
  const n = (await turnCount()) + 1;
  const box = await find('textarea[aria-label="Message Cosmo"]');
  await typeInto(box, text);
  await typeInto(box, ENTER);
  return turnDone(n); // this question's answer, never the previous one
}

// ---------------------------------------------------------------- processes
let backend, driver;
const commits = [];

before(async () => {
  assert.ok(existsSync(EXE), `desktop test build not found at ${EXE}: run npm run desktop:test-build`);
  backend = spawn(python(), [path.join(ROOT, "eval/live/backend_harness.py")], {
    cwd: ROOT,
    stdio: ["pipe", "pipe", "inherit"],
    env: { ...process.env, PYTHONUNBUFFERED: "1", COSMO_LIVE_PORT: String(API_PORT), COSMO_LIVE_AUTO_SIGNIN: "1",
      FRONTEND_URL: "http://localhost:3000", COSMO_APP_ORIGINS: "http://tauri.localhost" },
  });
  await new Promise((resolve, reject) => {
    backend.on("exit", (c) => reject(new Error(`backend exited (${c})`)));
    createInterface({ input: backend.stdout }).on("line", (l) => {
      if (l.startsWith("READY ")) resolve();
      else if (l.startsWith("COMMIT ")) commits.push(JSON.parse(l.slice(7)));
    });
  });
  const port = await freePort();
  driverUrl = `http://127.0.0.1:${port}`;
  driver = spawn(path.join(os.homedir(), ".cargo/bin/tauri-driver.exe"), ["--port", String(port), "--native-driver", findDriver()], {
    stdio: "ignore",
    // the app (launched by the driver) keeps its session here, and shows its built-in workspace screens
    env: { ...process.env, COSMO_KEYCHAIN_SERVICE: KEYCHAIN, COSMO_DESKTOP_UI: "workspace" },
  });
  await until(async () => (await fetch(`${driverUrl}/status`).then((r) => r.ok, () => false)), 20000, "tauri-driver");
  await newSession();
});

after(async () => {
  await endSession();
  driver?.kill();
  backend?.stdin.end();
  setTimeout(() => backend?.kill(), 2000).unref();
  // remove any keychain entries the test made
  for (const line of execFileSync("cmdkey.exe", ["/list"], { encoding: "utf8" }).split(/\r?\n/))
    if (line.includes(KEYCHAIN)) {
      const target = line.split("target=")[1]?.trim();
      if (target) execFileSync("cmdkey.exe", [`/delete:${target}`], { stdio: "ignore" });
    }
});

describe("Cosmo Assistant desktop window", () => {
  test("opens on the sign-in screen; Microsoft sign-in returns to the app; the session goes to the keychain", async () => {
    const link = await byText("Sign in with Microsoft", "a");
    const href = await exec("return arguments[0].href", { [ELEMENT]: link });
    assert.ok(href.startsWith(`http://127.0.0.1:${API_PORT}/api/auth/microsoft/login?return_to=`), href);
    assert.equal(decodeURIComponent(href.split("return_to=")[1]), "http://tauri.localhost/");
    assert.equal(keychainEntries(), 0, "nothing stored before sign-in");
    await click(link);
    await until(async () => (await bodyText()).includes("Live Tester"), 30000, "signed in");
    assert.doesNotMatch(await exec("return location.href"), /ms_code/, "the one-time code is removed from the address");
    await until(() => keychainEntries() >= 2, 10000, "keychain entries");
    const webStorage = await exec("return JSON.stringify({...localStorage, ...sessionStorage})");
    assert.doesNotMatch(webStorage, /token|eyJ/, "no token in web storage on desktop");
    await until(async () => (await exec("return !!document.querySelector('.live-dot.st-open')")), 15000, "live updates connected");
  });

  test("brief, then 'what about the meeting': Meeting Details in the conversation and the Inspector, no Sources", async () => {
    await click(await byText("Summarize today's brief and pending approvals"));
    const t1 = await turnDone(1);
    assert.match(t1, /Propulsion Readiness Review/);
    assert.match(t1, /No pending approvals/i);
    assert.match(t1, /calendar\.meetings/);
    assert.doesNotMatch(t1, /\bSources\b/i);
    const t2 = await ask("what about the meeting explain to me ?");
    for (const x of ["Meeting Details", "jamie@example.test", "Weekly on Wed (every 2 weeks)", "Accepted", "Declined", "Tentative", "No agenda"])
      assert.ok(t2.toLowerCase().includes(x.toLowerCase()), `meeting details show "${x}"`);
    assert.doesNotMatch(t2, /\bSources\b/i);
    await click(await byText("Open Meeting in Inspector"));
    const insp = await find('aside[aria-label="Inspector"]');
    await until(async () => (await textOf(insp)).toLowerCase().includes("attendees (3)"), 10000, "inspector content");
    await find('[role="separator"][aria-label="Resize Inspector"]');
    await click(await byText("Close Inspector"));
  });

  test("a document answer shows its excerpt, table and Source", async () => {
    const t = await ask("In SharePoint, what does the EX-PRP-002 propulsion spec say about valve response?");
    for (const x of ["Valve response shall be under 40 ms.", "Response (ms)", "Sources", "EX-PRP-002 Propulsion Spec.pdf", "Rev C", "SharePoint"])
      assert.ok(t.toLowerCase().includes(x.toLowerCase()), `document answer shows "${x}"`);
  });

  test("Inspect Diff, then Approve & Commit: the change is made exactly once", async () => {
    const before = commits.length;
    const t = await ask("merge GitLab MR !42");
    assert.match(t, /Needs your approval/i);
    await until(async () => (await bodyText()).includes("Waiting for your review"), 15000, "live toast");
    await find('[aria-label="1 waiting"]');
    assert.equal(commits.length, before, "staging sends nothing");
    await click(await byText("Review change"));
    const review = await find('section[aria-label="Review change"]');
    const commitButtons = () => wd("POST", s("/elements"), { using: "xpath", value: "//button[normalize-space(.)='Approve & Commit']" });
    assert.equal((await commitButtons()).length, 0, "step 2 is not offered before step 1");
    await click(await byText("Inspect Diff"));
    await until(async () => (await textOf(review)).includes("merge !42"), 10000, "diff shown");
    await click(await byText("Approve & Commit"));
    await until(async () => (await textOf(review)).includes("Done. The change was made."), 15000, "committed");
    await until(() => commits.length === before + 1, 5000, "commit reached the tool");
    await sleep(500);
    assert.deepEqual(commits.slice(before), [{ tool: "gitlab.merge_mr", number: 42 }], "exactly once");
  });

  test("Ctrl+K opens the command bar inside the window", async () => {
    await keys(CTRL, "k");
    const bar = await find('[role="dialog"][aria-label="Command bar"]');
    assert.match(await textOf(bar), /Today's brief/i);
    await keys(ESC);
    await until(async () => (await wd("POST", s("/elements"), { using: "css selector", value: '[role="dialog"]' })).length === 0, 5000, "closed");
  });

  test("Alt+Space anywhere in Windows brings Cosmo back with the command bar open", async () => {
    const api = `
      Add-Type @"
      using System; using System.Runtime.InteropServices;
      public static class W {
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
        [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
      }
"@`;
    // the window's handle, taken while it is visible (a minimized window is no longer reported as the main window)
    const handle = ps(`(Get-Process cosmo-workspace | Where-Object { $_.MainWindowTitle -eq "Cosmo Assistant" } | Select-Object -First 1).MainWindowHandle`);
    assert.match(handle, /^\d+$/, "found the Cosmo Assistant window");
    const h = `([IntPtr]${handle})`;
    const iconic = () => ps(`${api}; [W]::IsIconic(${h})`);
    ps(`${api}; [W]::ShowWindow(${h}, 6) | Out-Null`); // minimize
    await until(() => iconic() === "True", 5000, "window minimized");
    // press Alt+Space system-wide (VK_MENU 0x12, VK_SPACE 0x20; key up = 2), with Cosmo minimized and another app in front
    ps(`${api}; [W]::keybd_event(0x12,0,0,[UIntPtr]::Zero); [W]::keybd_event(0x20,0,0,[UIntPtr]::Zero); Start-Sleep -Milliseconds 80; [W]::keybd_event(0x20,0,2,[UIntPtr]::Zero); [W]::keybd_event(0x12,0,2,[UIntPtr]::Zero)`);
    await until(() => iconic() === "False", 8000, "window restored by Alt+Space");
    await find('[role="dialog"][aria-label="Command bar"]', 8000);
    await keys(ESC);
  });

  test("after closing and reopening the app, the keychain session signs you straight back in", async () => {
    await endSession(); // closes the app
    await sleep(1000);
    assert.ok(keychainEntries() >= 2, "the session stayed in the keychain");
    await newSession(); // launches it again
    await until(async () => (await bodyText()).includes("Live Tester"), 20000, "signed in from the keychain");
    assert.doesNotMatch(await bodyText(), /Sign in with Microsoft/);
  });

  test("signing out clears the keychain and returns to the sign-in screen; nothing jargon-y or audible anywhere", async () => {
    const text = await bodyText();
    assert.doesNotMatch(text, /\bgate(d|s)?\b/i);
    assert.equal(await exec("return document.querySelectorAll('audio,video').length"), 0);
    await click(await byText("Account menu"));
    await click(await byText("Sign out"));
    await byText("Sign in with Microsoft", "a");
    await until(() => keychainEntries() === 0, 10000, "keychain cleared");
  });
});
