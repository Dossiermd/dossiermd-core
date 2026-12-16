import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import ts from "typescript";
import { expect, it } from "vitest";

// ↔ tests/test_form_write_adoption_gate.py: pin which tests the switch registers.
// Remove this staging regression when full adoption becomes unconditional.
it.each([undefined, "0", "1"])("keeps scanner checks enabled with DM_FORM_WRITE_ADOPTION=%s", adoption => {
  const cases: { title: string; skipped: boolean }[] = [];
  function register(skipped = false) {
    const test = (title: string) => { cases.push({ title, skipped }); };
    test.skipIf = (condition: boolean) => register(skipped || condition);
    test.each = (values: unknown[]) => (title: string) => { values.forEach(() => test(title)); };
    return test;
  }
  // Evaluate the actual module's registration with isolated env values. Test bodies
  // are exercised by ordinary Vitest; this probe must not execute the red inventory.
  const source = readFileSync("src/lib/formWriteCoverage.test.ts", "utf8");
  runInNewContext(ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, {
    exports: {},
    process: { env: { DM_FORM_WRITE_ADOPTION: adoption } },
    require: (name: string) => name === "vitest"
      ? { it: register(), describe: (_title: string, body: () => void) => body() }
      : {},
  });
  expect(cases).toHaveLength(45);
  expect(cases.filter(test => test.skipped).map(test => test.title)).toEqual(
    adoption === "1" ? [] : ["covers all current operations and saving hosts"],
  );
});
