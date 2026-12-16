import { sessionSelectionIsComplete } from "./session-matrix";
import type { FullResult, TestCase, TestResult } from "./session-playwright";
// @ts-expect-error Node module is intentionally dependency-free JavaScript.
import { assertSessionResults } from "../../scripts/browser_session_harness.mjs";

/** Prints test titles/status and, for a failed case, every real error (message and stack). The gate
 * runs against a throwaway local stack whose credentials are worthless once the job ends, so hiding
 * error text only makes failures undiagnosable. */
const describe = (error: unknown) => error instanceof Error ? `${error.message}\n${error.stack ?? ""}` : String(error);
type ReportedError = { message?: string; stack?: string };
export default class SessionReporter {
  private selectionValid = false;
  onBegin(_config: unknown, suite: { allTests(): TestCase[] }) {
    this.selectionValid = sessionSelectionIsComplete(suite.allTests().map(test => test.title), process.env.DM_SESSION_E2E_PROFILE ?? "adapter", process.env.DM_SESSION_E2E_LOOPBACK === "1");
  }
  private results: { status: string; expectedStatus: string }[] = [];
  onTestEnd(test: TestCase, result: TestResult) {
    this.results.push({ status: result.status, expectedStatus: test.expectedStatus });
    process.stdout.write(`${test.title}: ${result.status}\n`);
    if (result.status !== "passed") for (const error of result.errors as ReportedError[]) process.stdout.write(`${error.stack ?? error.message ?? String(error)}\n`);
  }
  onError(error: ReportedError) { process.stderr.write(`Session setup/worker failed: ${error.stack ?? error.message ?? String(error)}\n`); }
  onEnd(result: FullResult) {
    try {
      if (!this.selectionValid) throw new Error("Incomplete session matrix selected");
      assertSessionResults(this.results);
      if (result.status !== "passed") throw new Error("Failed session run");
      process.stdout.write(`Session profile ${process.env.DM_SESSION_E2E_PROFILE ?? "adapter"}: ${this.results.length} executed, passed\n`);
    } catch (error) { process.stderr.write(`Session gate failed: requires nonzero, unskipped, passing cases. ${describe(error)}\n`); return { status: "failed" as const }; }
  }
}
