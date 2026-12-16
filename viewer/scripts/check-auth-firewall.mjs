import assert from "node:assert/strict";
import { forbidModules } from "../build/plugins.ts";

const inspect = forbidModules().moduleParsed;
for (const name of ["authMessages.ts", "useAuthRetry.ts"]) {
  assert.throws(() => inspect({ id: `/repo/web/src/lib/${name}`, dynamicallyImportedIds: [] }), /must not import/);
}
assert.doesNotThrow(() => inspect({ id: "/repo/web/src/lib/workouts.ts", dynamicallyImportedIds: [] }));
console.log("Auth module firewall: 3 checks passed.");
