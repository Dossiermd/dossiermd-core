// @ts-expect-error Node module is intentionally dependency-free JavaScript.
import { startHarness } from "../../scripts/browser_session_harness.mjs";
export default async function setup() {
  const harness = await startHarness();
  return () => harness.stop();
}
