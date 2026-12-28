import { api } from "@/lib/api";
import type { TakeOwnerProof } from "@/lib/ownerAdmission";

/**
 * The re-auth forms without the password exchange, for tests of what surrounds it. Use it as
 * `vi.mock("@/lib/opaqueAccount", async (original) =>
 *    (await import("@/test/passwordProof")).withoutExchange(await original()));`
 * and expect `...proofOf("the password")` in the request. The exchange itself is covered by
 * `lib/opaqueAccount.test.ts` and `components/OpaqueAccountForms.test.tsx`.
 */
type SecondFactor = () => Promise<object>;

export const proofOf = (password: string) => ({ opaque_ceremony_id: "ceremony", opaque_ke3: `proves ${password}` });

/** The finish of a password change, as the stand-in sends it. */
export const changeOf = (current: string, next: string) => ({ ke3: `proves ${current}`, opaque_record: `record of ${next}` });

/** What each proof's start carried of a mailed sign-in code, newest last. */
export const admittedWith: ReturnType<TakeOwnerProof>[] = [];
const started = (admission?: TakeOwnerProof) => { admittedWith.push(admission?.()); };

export const withoutExchange = (actual: object) => ({
  ...actual,
  passwordProofFields: async (field: string, password: string, _account: unknown, opts?: { omit?: boolean; admission?: TakeOwnerProof }) => {
    started(opts?.admission);
    return { ...(opts?.omit ? {} : { [field]: "" }), ...proofOf(password) };
  },
  opaqueEmailChangeFields: async ({ newEmail, password, admission }: { newEmail: string; password: string; admission?: TakeOwnerProof }) => {
    started(admission);
    return { current_password: "", opaque_rebind: `record under ${newEmail}`, ...proofOf(password) };
  },
  changeOpaquePassword: async (p: { currentPassword: string; newPassword: string; secondFactor?: SecondFactor; admission?: TakeOwnerProof }) => {
    started(p.admission);
    return api.opaqueChangePasswordFinish({ ...changeOf(p.currentPassword, p.newPassword), ...await p.secondFactor?.() } as never);
  },
});
