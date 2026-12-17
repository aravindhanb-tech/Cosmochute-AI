import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";

const codes = (process.env.COSMO_E2E_CODES ?? "").split(",").filter(Boolean);
let nextCode = 0;

/** Sign in the way the backend's Microsoft callback does: it sends the browser back with a one-time code. */
async function signIn(page: Page) {
  const code = codes[nextCode++];
  if (!code) throw new Error("out of sign-in codes");
  await page.goto(`/?ms_code=${encodeURIComponent(code)}`);
  await expect(page.getByText("Live Tester")).toBeVisible();
  await expect(page).not.toHaveURL(/ms_code/);
}

const commits = () =>
  readFileSync(process.env.COSMO_E2E_LOG!, "utf8")
    .split("\n")
    .filter((l) => l.startsWith("COMMIT "))
    .map((l) => JSON.parse(l.slice(7)));

async function ask(page: Page, text: string) {
  const box = page.getByRole("textbox", { name: "Message Cosmo" });
  await box.fill(text);
  await box.press("Enter");
  const turns = page.locator("article.turn");
  await expect(turns.last()).toHaveAttribute("data-turn-state", "done");
  return turns.last();
}

async function noJargonOrAudio(page: Page) {
  const text = await page.locator("body").innerText();
  expect(text).not.toMatch(/\bgate(d|s)?\b/i);
  expect(await page.locator("audio, video").count()).toBe(0);
  expect(await page.getByRole("button", { name: /speak|speaker|read aloud|play/i }).count()).toBe(0);
  expect(await page.evaluate(() => (window as unknown as { __spoken: number }).__spoken)).toBe(0);
}

test.beforeEach(async ({ page }) => {
  // count any attempt to speak, so the test proves Cosmo never talks back
  await page.addInitScript(() => {
    (window as unknown as { __spoken: number }).__spoken = 0;
    if ("speechSynthesis" in window) window.speechSynthesis.speak = () => void ((window as unknown as { __spoken: number }).__spoken += 1);
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      (window as unknown as { __spoken: number }).__spoken += 1;
      return play.call(this);
    };
  });
});

test("signed out: only the sign-in screen, which returns to this app after Microsoft sign-in", async ({ page, baseURL }) => {
  await page.goto("/");
  const btn = page.getByRole("link", { name: "Sign in with Microsoft" });
  await expect(btn).toBeVisible();
  const href = await btn.getAttribute("href");
  expect(href).toContain("/api/auth/microsoft/login?return_to=");
  expect(decodeURIComponent(href!.split("return_to=")[1]!)).toBe(`${baseURL}/`);
  await expect(page.getByRole("textbox", { name: "Message Cosmo" })).toHaveCount(0);
  // a used or invented code is refused in words
  await page.goto("/?ms_code=not-a-real-code");
  await expect(page.getByRole("alert")).toContainText(/invalid or expired/i);
});

test("brief, then 'what about the meeting': full Meeting Details, no Sources, live connection", async ({ page }) => {
  await signIn(page);
  await expect(page.getByLabel("Live updates Live")).toBeVisible();

  await page.getByRole("button", { name: "Summarize today's brief and pending approvals" }).click();
  const t1 = page.locator("article.turn").last();
  await expect(t1).toHaveAttribute("data-turn-state", "done");
  const brief = t1.locator('[data-block="daily_brief"]');
  await expect(brief).toContainText("Propulsion Readiness Review");
  await expect(brief).toContainText("13:00");
  await expect(brief).toContainText("No pending approvals");
  await expect(t1.getByRole("list", { name: "Tools used" })).toContainText("calendar.meetings");
  await expect(t1.getByRole("list", { name: "Tools used" })).toContainText("approvals.pending");
  await expect(t1.getByRole("complementary", { name: "Sources" })).toHaveCount(0);

  const t2 = await ask(page, "what about the meeting explain to me ?");
  const md = t2.locator('[data-block="meeting_detail"]');
  await expect(md).toContainText("Propulsion Readiness Review");
  await expect(md).toContainText("jamie@example.test");
  await expect(md).toContainText("Weekly on Wed (every 2 weeks)");
  await expect(md).toContainText(/no agenda/i);
  for (const [name, rsvp] of [["Avery Example", "Accepted"], ["Casey Example", "Declined"], ["Quinn Example", "Tentative"]])
    await expect(md.locator("li", { hasText: name })).toContainText(rsvp);
  await expect(md.getByRole("link", { name: "Join meeting" })).toHaveAttribute("href", "https://teams.example.test/l/meetup-join/propulsion");
  await expect(t2.getByRole("list", { name: "Tools used" })).toContainText("calendar.get_meeting_details");
  await expect(t2.getByRole("complementary", { name: "Sources" })).toHaveCount(0);

  // the Inspector shows the same block in full, beside the conversation
  await t2.getByRole("button", { name: "Open Meeting in Inspector" }).click();
  const inspector = page.getByRole("complementary", { name: "Inspector" });
  await expect(inspector.locator('[data-block="meeting_detail"]')).toContainText("Attendees (3)");
  await expect(page.getByRole("separator", { name: "Resize Inspector" })).toBeVisible();
  await inspector.getByRole("button", { name: "Close Inspector" }).click();
  await expect(inspector).toHaveCount(0);
  await noJargonOrAudio(page);
});

test("the brief's Details button opens that meeting", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "Summarize today's brief and pending approvals" }).click();
  await expect(page.locator('[data-block="daily_brief"]')).toBeVisible();
  await page.locator('[data-block="daily_brief"]').getByRole("button", { name: "Details" }).first().click();
  const t = page.locator("article.turn").last();
  await expect(t).toHaveAttribute("data-turn-state", "done");
  await expect(t.locator('[data-block="meeting_detail"]')).toContainText("jamie@example.test");
});

test("a document answer shows the excerpt, its table and its Source", async ({ page }) => {
  await signIn(page);
  const t = await ask(page, "In SharePoint, what does the EX-PRP-002 propulsion spec say about valve response?");
  const doc = t.locator('[data-block="docling_excerpt"]');
  await expect(doc).toContainText("Valve response shall be under 40 ms.");
  await expect(doc.getByRole("columnheader", { name: "Response (ms)" })).toBeVisible();
  await expect(doc.getByRole("cell", { name: "32" })).toBeVisible();
  const sources = t.getByRole("complementary", { name: "Sources" });
  await expect(sources).toContainText("EX-PRP-002 Propulsion Spec.pdf");
  await expect(sources).toContainText("Rev C");
  await expect(sources).toContainText("Section 4.2");
  await expect(sources).toContainText("SharePoint");
});

test("Teams, GitLab and WayPoint answers render their own blocks and never Sources", async ({ page }) => {
  await signIn(page);
  for (const [q, block, text] of [
    ["show my recent Teams messages", "teams_summary", "Hot-fire test moved to Friday"],
    ["list open GitLab merge requests", "gitlab_mr_status", "!42 Throttle valve timing fix"],
    ["what changed recently in WayPoint requirements", "waypoint_milestone", "EX-PRP-011"],
  ] as const) {
    const t = await ask(page, q);
    await expect(t.locator(`[data-block="${block}"]`)).toContainText(text);
    await expect(t.getByRole("complementary", { name: "Sources" })).toHaveCount(0);
  }
  await noJargonOrAudio(page);
});

test("a change waits for Inspect Diff, then Approve & Commit makes it exactly once", async ({ page }) => {
  await signIn(page);
  const before = commits().length;
  const t = await ask(page, "merge GitLab MR !42");
  const card = t.locator('[data-block="approval_diff"]');
  await expect(card).toContainText("Needs your approval");
  await expect(card.getByRole("list", { name: "Approval steps" })).toContainText("Inspect Diff");
  // the live stream announces it: toast and the Approvals badge
  await expect(page.getByRole("status").filter({ hasText: "Waiting for your review" })).toBeVisible();
  await expect(page.getByLabel("1 waiting")).toBeVisible();
  expect(commits().length).toBe(before);

  await card.getByRole("button", { name: "Review change" }).click();
  const review = page.getByRole("region", { name: "Review change" });
  await expect(review.getByRole("button", { name: "Approve & Commit" })).toHaveCount(0); // step 2 only after step 1
  await review.getByRole("button", { name: "Inspect Diff" }).click();
  await expect(review.getByLabel("Exact change")).toContainText("merge !42");
  await review.getByRole("button", { name: "Approve & Commit" }).click();
  await expect(review.getByRole("status").filter({ hasText: "Done. The change was made." })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Change made" })).toBeVisible();
  await expect(page.getByLabel(/waiting$/)).toHaveCount(0);
  await expect.poll(() => commits().length).toBe(before + 1);
  expect(commits().at(-1)).toEqual({ tool: "gitlab.merge_mr", number: 42 });
  await noJargonOrAudio(page);
});

test("Approvals page: a dismissed change sends nothing", async ({ page }) => {
  await signIn(page);
  const before = commits().length;
  await ask(page, "merge GitLab MR !43");
  await page.getByRole("link", { name: /^Approvals/ }).click();
  await expect(page).toHaveURL(/\/approvals$/);
  const list = page.getByRole("region", { name: "Waiting for your review" });
  await expect(list).toContainText("Merge MR !43");
  const review = page.getByRole("region", { name: "Review change" });
  await review.getByRole("button", { name: "Dismiss" }).click();
  await expect(review.getByRole("status").filter({ hasText: "Dismissed. Nothing was sent." })).toBeVisible();
  await expect(list).toContainText("No pending approvals");
  expect(commits().length).toBe(before);
});

test("command bar: Ctrl+K opens it, filters actions, and asks Cosmo", async ({ page }) => {
  await signIn(page);
  await page.keyboard.press("Control+k");
  const bar = page.getByRole("dialog", { name: "Command bar" });
  await expect(bar).toBeVisible();
  await bar.getByRole("combobox").fill("teams");
  await expect(bar.getByRole("option")).toHaveCount(2); // "Ask Cosmo: …" and the Teams action
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(bar).toHaveCount(0);
  const t = page.locator("article.turn").last();
  await expect(t).toHaveAttribute("data-turn-state", "done");
  await expect(t.locator('[data-block="teams_summary"]')).toBeVisible();

  await page.keyboard.press("Control+k");
  await bar.getByRole("combobox").fill("list open GitLab merge requests");
  await page.keyboard.press("Enter");
  await expect(page.locator("article.turn").last().locator('[data-block="gitlab_mr_status"]')).toBeVisible();
  await page.keyboard.press("Control+k");
  await page.keyboard.press("Escape");
  await expect(bar).toHaveCount(0);
});

test("voice is microphone input only: speech becomes text, nothing is ever played back", async ({ page }) => {
  await signIn(page);
  const mic = page.getByRole("button", { name: "Voice input" });
  await mic.click();
  await expect(page.getByRole("status").filter({ hasText: "Listening" })).toBeVisible();
  await page.waitForTimeout(800); // the fake microphone produces real audio frames
  await page.getByRole("button", { name: "Stop voice input" }).click();
  await expect(page.getByRole("textbox", { name: "Message Cosmo" })).toHaveValue("what's on my calendar today");
  await page.getByRole("button", { name: "Send" }).click();
  const t = page.locator("article.turn").last();
  await expect(t).toHaveAttribute("data-turn-state", "done");
  await expect(t.getByText("spoken")).toBeVisible();
  await expect(t.locator('[data-block="daily_brief"]')).toBeVisible();
  await noJargonOrAudio(page);
});

test("the session survives a reload in this tab, and signing out ends it", async ({ page }) => {
  await signIn(page);
  await page.reload();
  await expect(page.getByText("Live Tester")).toBeVisible();
  const stored = await page.evaluate(() => sessionStorage.getItem("cosmo.workspace.session"));
  expect(stored).toBeTruthy();
  expect(await page.evaluate(() => Object.keys(localStorage).filter((k) => /session|token/i.test(k)))).toEqual([]);
  await page.getByRole("button", { name: "Account menu" }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page.getByRole("link", { name: "Sign in with Microsoft" })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem("cosmo.workspace.session"))).toBeNull();
  // the old token no longer works on the server either
  const token = JSON.parse(stored!).token as string;
  const res = await page.request.get("/api/aios/approvals", { headers: { Authorization: `Bearer ${token}` } });
  expect([401, 403]).toContain(res.status());
});
