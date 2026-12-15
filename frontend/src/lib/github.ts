import { apiGet, apiPost } from "@/lib/api";
import {
  emptyGitHubList,
  type GitHubActivity,
  type GitHubCodeOwner,
  type GitHubData,
  type GitHubIssue,
  type GitHubList,
  type GitHubPrCheckResult,
  type GitHubPull,
  type GitHubRun,
} from "@/lib/types";

async function safeList<T>(path: string, uid: string): Promise<GitHubList<T>> {
  try {
    return await apiGet<GitHubList<T>>(path, uid);
  } catch (e) {
    return emptyGitHubList<T>(e instanceof Error ? e.message : "GitHub request failed");
  }
}

/** Load live GitHub data for the signed-in role. Errors (not configured, 403 for roles without
 *  GitHub access, API failures) are carried in each list's `error`; there is never sample data. */
export async function loadGitHub(uid: string): Promise<GitHubData> {
  const [pulls, issues, runs, activity, codeowners] = await Promise.all([
    safeList<GitHubPull>("/api/github/pulls?state=open&limit=30", uid),
    safeList<GitHubIssue>("/api/github/issues?state=open&limit=30", uid),
    safeList<GitHubRun>("/api/github/actions/runs?limit=20", uid),
    safeList<GitHubActivity>("/api/github/activity?limit=30", uid),
    safeList<GitHubCodeOwner>("/api/github/codeowners", uid),
  ]);
  return { pulls, issues, runs, activity, codeowners };
}

export const runPrChecks = (uid: string, number: number): Promise<GitHubPrCheckResult> =>
  apiPost<GitHubPrCheckResult>("/api/github/pulls/check", { user: uid, number });

export function runBadge(run: GitHubRun): { cls: string; label: string } {
  if (run.status !== "completed") return { cls: "warn", label: run.status || "queued" };
  if (run.conclusion === "success") return { cls: "ok", label: "success" };
  if (run.conclusion === "skipped" || run.conclusion === "cancelled" || run.conclusion === "neutral") {
    return { cls: "", label: run.conclusion };
  }
  return { cls: "bad", label: run.conclusion || "failed" };
}

export function pullBadge(pr: GitHubPull): { cls: string; label: string } {
  if (pr.state === "merged") return { cls: "ok", label: "merged" };
  if (pr.state === "closed") return { cls: "", label: "closed" };
  return { cls: "warn", label: pr.draft ? "draft" : "open" };
}

/** Human-readable reason when a GitHub list is empty. */
export function githubEmptyText(list: GitHubList<unknown>, what: string): string {
  if (list.error) return list.error;
  if (!list.configured) return "GitHub is not connected. Set GITHUB_TOKEN and GITHUB_REPO in the backend environment.";
  return `No ${what} in ${list.repo}.`;
}
