import { readFileSync } from "node:fs";
import { expect, it } from "vitest";
import type { RecentError } from "@/lib/api";
import { bugReportSections, bugReportText, bugReportUrl, MAX_DOING } from "./bugReport";

// TWIN: the operator app's `BugReportTest.kt`, on the same fixture.
const fixture = JSON.parse(readFileSync("../tests/fixtures/bug_report_v1.json", "utf8")) as {
  error: RecentError;
  doing: string;
  title: string;
  answers: Record<string, string>;
  headings: Record<string, string>;
};
const { error, doing, title, answers, headings } = fixture;

it("fills in the public bug form", () => {
  const url = new URL(bugReportUrl(error, doing));
  expect(url.origin + url.pathname).toBe("https://github.com/Dossiermd/dossiermd-core/issues/new");
  expect(Object.fromEntries(url.searchParams)).toEqual({ template: "bug-report.yml", title, ...answers });
});

it("answers questions that the form has", () => {
  const form = readFileSync("../.github/ISSUE_TEMPLATE/bug-report.yml", "utf8");
  for (const id of Object.keys(answers)) expect(form).toContain(`id: ${id}\n`);
  expect(form).toContain(`- ${answers.surface}\n`);
});

it("shows and copies the same words as the link carries", () => {
  expect(bugReportSections(error, doing).map(({ heading, body }) => [heading, body])).toEqual(
    Object.entries(answers).map(([id, body]) => [headings[id], body]),
  );
  const parts = Object.entries(answers).map(
    ([id, body]) => `### ${headings[id]}\n\n${id === "logs" ? `\`\`\`text\n${body}\n\`\`\`` : body}`,
  );
  expect(bugReportText(error, doing)).toBe([title, ...parts].join("\n\n"));
});

it("keeps the link short enough for GitHub in any script", () => {
  expect(bugReportUrl(error, "漢".repeat(MAX_DOING)).length).toBeLessThan(8000);
});
