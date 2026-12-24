import type { RecentError } from "@/lib/api";

/** TWIN: the operator app's `BugReport.kt`. Both tests read `tests/fixtures/bug_report_v1.json`. */
const REPO = "https://github.com/Dossiermd/dossiermd-core";
export const PRIVATE_REPORT_URL = `${REPO}/security/advisories/new`;
/** Keeps the whole report within the 8 KB address that GitHub accepts, in any script. */
export const MAX_DOING = 500;

const SURFACE = "Server or API";

export function errorTitle(error: RecentError): string {
  return `${error.status} on ${error.method} ${error.route}${error.error ? `: ${error.error}` : ""}`;
}

/** The answers to `.github/ISSUE_TEMPLATE/bug-report.yml`, by the id of each question. */
function answers(error: RecentError, doing: string) {
  return {
    "what-happened": `The server answered ${error.status} to ${error.method} ${error.route}.`,
    steps: doing.trim() || "Not known. The error was found in the operator console.",
    surface: SURFACE,
    version: error.version,
    logs: [
      `status=${error.status} ${error.method} ${error.route}`,
      `error=${error.error ?? "none (the server refused the request itself)"}`,
      `last_seen=${error.last_at} times_in_a_week=${error.count} request_id=${error.request_id}`,
      ...error.frames,
    ].join("\n"),
  };
}

const HEADINGS = {
  "what-happened": "What happened",
  steps: "Steps to reproduce",
  surface: "Where",
  version: "Version",
  logs: "Logs",
};

/** The report in parts, for the page to show in full before anything leaves. */
export function bugReportSections(error: RecentError, doing: string): { heading: string; body: string; code: boolean }[] {
  return Object.entries(answers(error, doing)).map(([id, body]) => ({
    heading: HEADINGS[id as keyof typeof HEADINGS],
    body,
    code: id === "logs",
  }));
}

/** The same report, in GitHub's own layout. */
export function bugReportText(error: RecentError, doing: string): string {
  const sections = bugReportSections(error, doing).map(
    ({ heading, body, code }) => `### ${heading}\n\n${code ? `\`\`\`text\n${body}\n\`\`\`` : body}`,
  );
  return [errorTitle(error), ...sections].join("\n\n");
}

/** The public bug form, filled in. Nothing is sent until the person submits it on GitHub. */
export function bugReportUrl(error: RecentError, doing: string): string {
  const query = new URLSearchParams({
    template: "bug-report.yml",
    title: errorTitle(error),
    ...answers(error, doing),
  });
  return `${REPO}/issues/new?${query}`;
}
