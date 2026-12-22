import { vi } from "vitest";

/**
 * Argon2id at its smallest cost, for tests of the forms around a password. Use it as
 * `vi.mock("@noble/hashes/argon2.js", () => import("@/test/fastArgon2"))`. The real cost
 * (19 MiB in JavaScript) took longer than Testing Library's wait on a busy CI runner, so those
 * tests failed at random. The result still depends on the password and the salt; the real
 * parameters are covered by lib/tnoCrypto.test.ts, lib/opaqueAccount.test.ts and lib/api.test.ts.
 */
const actual = await vi.importActual<typeof import("@noble/hashes/argon2.js")>("@noble/hashes/argon2.js");

export const argon2idAsync: typeof actual.argon2idAsync = (password, salt, opts) =>
  actual.argon2idAsync(password, salt, { ...opts, t: 1, m: 8 });
