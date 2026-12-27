import { describe, expect, it, vi } from "vitest";
import { access, CONTEXT, deferred, json, refusal, sessionHarness } from "./browserSession.testSupport";
import { type BrowserSessionCoordinator, newBrowserOperationId, PASSWORD_NOT_CHANGED, type SigninReservation } from "@dossiermd/shared/browserSession";
export function realmVectors(realm: "user" | "admin") {
  describe(`${realm} cookie coordinator`, () => {
    // Operator enrollment ends without a session. Only the admin realm may
    // accept the strict non-session outcome; it retires exactly the matching reservation.
    if (realm === "admin") {
      it("retires admin non-session reservations and signs in afresh", async () => {
        const h = sessionHarness(realm);
        h.noCookie();
        const reservations: { operation_id: string; epoch: number }[] = [];
        try {
          for (const reason of ["enrollment_required", "enrolled"] as const) {
            const refreshes = h.count("refresh");
            const broadcasts = h.messages.length;
            const result = await h.session.completeSignin(async (reserved) => {
              reservations.push(reserved);
              return { kind: "no_session", reason };
            });
            expect(result).toEqual({ kind: "no_session", reason });
            expect(h.session.snapshot()).toBeNull();
            expect(h.session.state()).toBe("signed_out");
            expect(h.pending("signin")).toBeNull();
            expect(h.count("refresh")).toBe(refreshes);
            expect(h.messages.slice(broadcasts)).not.toContainEqual(expect.objectContaining({ kind: "refresh" }));
            expect(h.messages.slice(broadcasts)).not.toContainEqual(expect.objectContaining({ kind: "sync" }));
            expect(h.lockEvents[h.lockEvents.length - 1]).toBe("release");
          }
          const send = vi.fn(async (reserved: SigninReservation) => {
            reservations.push(reserved);
            return access(0, "fresh-operator");
          });
          await h.session.completeSignin(send);
          expect(send).toHaveBeenCalledTimes(1);
          expect(new Set(reservations.map((r) => r.operation_id)).size).toBe(3);
          expect(reservations.map((r) => r.epoch)).toEqual([
            reservations[0].epoch, reservations[0].epoch + 1, reservations[0].epoch + 2,
          ]);
          expect(h.session.snapshot()?.access_token).toBe("fresh-operator");
          expect(h.pending("signin")).toBeNull();
        } finally { h.session.dispose(); }
      });

      it("a deferred non-session result superseded by a newer sign-in never retires it", async () => {
        const h = sessionHarness(realm); const sibling = h.make();
        h.noCookie();
        const result = deferred<unknown>(); const sent = deferred<void>();
        try {
          const stale = h.session.completeSignin(async () => { sent.resolve(); return result.promise; })
            .then(() => "completed", (e: Error) => e.message);
          await sent.promise;
          const newer = sibling.beginSignin(); // new boundary now; waits for the realm lock
          for (let i = 0; i < 10; i++) await Promise.resolve();
          // The boundary fence aborts the stale caller; its callback still finishes under the
          // lock, and the newer reservation can only start after that callback released it.
          expect(["Aborted", "Session changed"]).toContain(await stale);
          result.resolve({ kind: "no_session", reason: "enrolled" });
          const reserved = await newer;
          expect(h.pending("signin")).toMatchObject({ operation_id: reserved.operation_id, reserved_epoch: reserved.epoch });
          await sibling.completeSignin(async () => access(0, "newer-operator"));
          expect(sibling.snapshot()?.access_token).toBe("newer-operator");
          expect(h.pending("signin")).toBeNull();
        } finally { h.session.dispose(); sibling.dispose(); }
      });
    }

    if (realm === "user") {
      it.each(["enrollment_required", "enrolled"] as const)("rejects operator outcome %s in the patient realm", async (reason) => {
        const h = sessionHarness(realm);
        h.noCookie();
        try {
          await h.session.beginSignin();
          const pending = h.pending("signin");
          const refreshes = h.count("refresh");
          const broadcasts = h.messages.length;
          await expect(h.session.completeSignin(async () => ({ kind: "no_session", reason })))
            .rejects.toThrow("Invalid sign-in response");
          expect(h.pending("signin")).toEqual(pending);
          expect(h.session.snapshot()).toBeNull();
          expect(h.count("refresh")).toBe(refreshes);
          expect(h.messages.length).toBe(broadcasts);
        } finally { h.session.dispose(); }
      });

      it("retains the patient TOTP reservation until a real session completes", async () => {
        const h = sessionHarness(realm);
        h.noCookie();
        const operations: string[] = [];
        try {
          const challenge = { totp_required: true, challenge: "patient-totp" };
          expect(await h.session.completeSignin(async (r) => {
            operations.push(r.operation_id);
            return challenge;
          })).toEqual(challenge);
          expect(h.pending("signin")).not.toBeNull();
          expect(h.session.snapshot()).toBeNull();
          await h.session.completeSignin(async (r) => {
            operations.push(r.operation_id);
            return access(0, "patient-after-totp");
          });
          expect(new Set(operations).size).toBe(1);
          expect(h.session.snapshot()?.access_token).toBe("patient-after-totp");
          expect(h.pending("signin")).toBeNull();
        } finally { h.session.dispose(); }
      });
    }

    it.each([
      undefined,
      { kind: "no_session", reason: "unknown" },
      { kind: "no_session", reason: "enrolled", access_token: "unexpected" },
      { kind: "no_session", reason: "enrollment_required", challenge_id: "unexpected" },
    ])("rejects malformed sign-in responses without enrollment cleanup (%j)", async (result) => {
      const h = sessionHarness(realm);
      h.noCookie();
      try {
        await h.session.beginSignin();
        const pending = h.pending("signin");
        await expect(h.session.completeSignin(async () => result)).rejects.toThrow("Invalid sign-in response");
        expect(h.pending("signin")).toEqual(pending);
        expect(h.session.snapshot()).toBeNull();
      } finally { h.session.dispose(); }
    });

    it.each(["NotSupportedError", "TypeError"])("preserves the owner on a lock programming error (%s)", async (name) => {
      const h = sessionHarness(realm); await h.establishSession();
      const owner = h.session.snapshot();
      vi.spyOn(h.browser.locks, "request").mockRejectedValueOnce(new DOMException("Invalid options", name));
      try {
        expect(await h.session.refresh(owner)).toBe("unreachable");
        expect(h.session.snapshot()).toEqual(owner);
        expect(h.session.state()).toBe("active");
        expect(h.count("logout")).toBe(0);
      } finally { h.session.dispose(); }
    });
    it("blocks issuance on a genuine lock SecurityError", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      vi.spyOn(h.browser.locks, "request").mockRejectedValueOnce(new DOMException("Denied", "SecurityError"));
      await h.session.refresh(h.session.snapshot());
      expect(h.session.snapshot()).toBeNull();
      expect(h.session.state()).toBe("capability_blocked");
      h.session.dispose();
    });
    it("never sends an unlocked cookie mutation when Web Locks stay denied", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      const owner = h.session.snapshot()!;
      vi.spyOn(h.browser.locks, "request").mockRejectedValue(new DOMException("Denied", "SecurityError"));
      try {
        await h.session.refresh(owner);
        expect(h.session.snapshot()).toBeNull();
        expect(h.session.state()).toBe("capability_blocked");
        for (let i = 0; i < 20; i++) await Promise.resolve();
        expect(h.count("logout")).toBe(0); // A delayed clear-cookie must not erase a sibling's newer sign-in.
        expect(h.count("refresh")).toBe(1); // Only the initial bootstrap.
      } finally { h.session.dispose(); }
    });
    it("detects blocked context cookies after a non-terminal binding refusal", async () => {
      const h = sessionHarness(realm);
      h.queue(json({ context_id: CONTEXT, epoch: 0 }));
      h.queue(json({ detail: { code: "auth_context_superseded" } }, 409));
      h.queue(json({ context_id: "33333333-3333-4333-8333-333333333333", epoch: 0 }));
      try {
        await h.session.bootstrap();
        expect(h.session.state()).toBe("cookies_blocked");
        expect(h.session.snapshot()).toBeNull();
        expect(h.sent.some(r => r.body.action === "begin_signin")).toBe(false);
      } finally { h.session.dispose(); }
    });
    it("a sign-in closed at its second step still opens the login page, and its own tab can finish it", async () => {
      const h = sessionHarness(realm); h.noCookie();
      await h.session.completeSignin(async () => ({ challenge_id: "c", options: {} }));
      const reopened = h.make(); await reopened.bootstrap();
      expect(reopened.state()).toBe("signed_out"); expect(h.boundaryCount).toBe(1);
      await h.session.completeSignin(async () => access(0));
      expect(h.session.snapshot()).not.toBeNull(); expect(h.pending("signin")).toBeNull();
      reopened.dispose(); h.session.dispose();
    });
    it("a sign-in whose answer was lost is signed in after a reload", async () => {
      const h = sessionHarness(realm); h.noCookie();
      await expect(h.session.completeSignin(() => Promise.reject(new TypeError("lost")))).rejects.toThrow();
      h.session.dispose();
      const reopened = h.make();
      h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(json(access(0)));
      await reopened.bootstrap();
      expect(reopened.state()).toBe("active"); expect(h.pending("signin")).toBeNull();
      reopened.dispose();
    });
    it("blocks issuance when the lock capability is absent", async () => {
      const h = sessionHarness(realm); h.session.dispose();
      const session = h.make({ locks: {} as LockManager });
      await session.bootstrap();
      expect(session.state()).toBe("capability_blocked");
      expect(session.snapshot()).toBeNull(); expect(h.sent.length).toBe(0);
      session.dispose();
    });
    it.each([undefined, "same-origin", "include"])("uses the explicit cookie credentials setting %s on every coordinator request", async (setting) => {
      vi.stubEnv("VITE_BROWSER_CREDENTIALS", setting);
      const h = sessionHarness(realm);
      try {
        await h.establishSession();
        await h.session.beginSignin();
        await h.session.completeSignin(async () => access());
        await h.session.refresh(h.session.snapshot());
        await h.session.logout();
        expect(h.sent.length).toBeGreaterThan(3);
        expect(h.sent.every((r) => r.init.credentials === (setting ?? "same-origin"))).toBe(true);
      } finally { h.session.dispose(); vi.unstubAllEnvs(); }
    });
    it.each(["omit", "", "INCLUDE"])("refuses the unsupported cookie credentials setting %s", (setting) => {
      vi.stubEnv("VITE_BROWSER_CREDENTIALS", setting);
      try { expect(() => sessionHarness(realm)).toThrow(/VITE_BROWSER_CREDENTIALS/); }
      finally { vi.unstubAllEnvs(); }
    });
    it("shares one refresh across tabs under the realm lock without persisting credentials", async () => {
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      h.setGeneration(2);
      await Promise.all([h.session.refresh(h.session.snapshot()), second.refresh(second.snapshot())]);
      expect(h.count("refresh")).toBe(3); // each ownerless tab verifies cookies; one subsequent rotation
      expect(second.snapshot()?.refresh_generation).toBe(2);
      expect(h.sent.every((r) => r.locked)).toBe(true);
      expect(h.sent.every((r) => r.init.credentials === "same-origin")).toBe(true);
      expect(h.storage.getItem(realm === "user" ? "mm-tokens" : "mm_admin_access")).toBeNull();
      expect(h.pending("refresh")).toBeNull();
      h.session.dispose(); second.dispose();
    });
    it("shares a queued refresh even when publication delivery is delayed", async () => {
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      h.setGeneration(2); h.delayBroadcasts();
      const first = h.session.refresh(h.session.snapshot()); const next = second.refresh(second.snapshot());
      await first;
      for (let i = 0; i < 20; i++) await Promise.resolve();
      expect(h.count("refresh")).toBe(3);
      h.deliverBroadcasts(); await next;
      expect(second.snapshot()?.refresh_generation).toBe(2); h.session.dispose(); second.dispose();
    });
    it("a sibling's newer generation with the SAME access token does not answer a rejected call", async () => {
      // A CI failure (multi-tab refresh race): two tabs each rotate at load. Rotations minted in one second are
      // byte-identical access JWTs, so a tab's owner moved to generation 2 while still holding the token a
      // request had been sent with. That request's 401 was answered "ok" with no refresh at all, the retry
      // re-sent the same rejected token, and its second 401 ended the session for every tab.
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      const rejected = second.snapshot()!; // the owner the 401'd request was sent with
      h.queue(json(access(2, rejected.access_token))); // sibling rotates; same-second issuance repeats the token
      await h.session.refresh(h.session.snapshot());
      expect(second.snapshot()).toMatchObject({ refresh_generation: 2, access_token: rejected.access_token });
      const before = h.count("refresh");
      h.setGeneration(3);
      expect(await second.refresh(rejected)).toBe("ok");
      expect(h.count("refresh") - before).toBe(1); // a real refresh, not a free pass
      expect(second.snapshot()?.access_token).not.toBe(rejected.access_token);
      expect(second.snapshot()?.refresh_generation).toBe(3);
      h.session.dispose(); second.dispose();
    });
    it("a sibling's publication with a different access token still answers a rejected call without another rotation", async () => {
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      const rejected = second.snapshot()!;
      h.setGeneration(2);
      await h.session.refresh(h.session.snapshot());
      const before = h.count("refresh");
      expect(await second.refresh(rejected)).toBe("ok");
      expect(h.count("refresh") - before).toBe(0);
      expect(second.snapshot()?.refresh_generation).toBe(2);
      h.session.dispose(); second.dispose();
    });
    it.each([2, 2 ** 40])("reconciles a completed refresh when the lock is free but its broadcast is delayed (receipt generation %s)", async (receiptGeneration) => {
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      const before = h.count("refresh");
      h.setGeneration(2); h.delayBroadcasts();
      await h.session.refresh(h.session.snapshot()); // lock is released before B even starts
      expect(h.lockEvents[h.lockEvents.length - 1]).toBe("release");
      const prefix = realm === "user" ? "dm-auth" : "dm-admin-auth";
      expect(JSON.parse(h.storage.getItem(`${prefix}-refresh-completed`)!)).toEqual({
        realm, context_id: CONTEXT, epoch: 2, session_id: access().session_id, generation: 2, request_id: expect.any(String),
      });
      const receipt = JSON.parse(h.storage.getItem(`${prefix}-refresh-completed`)!);
      h.storage.setItem(`${prefix}-refresh-completed`, JSON.stringify({ ...receipt, generation: receiptGeneration }));
      const next = second.refresh(second.snapshot());
      for (let i = 0; i < 30; i++) await Promise.resolve();
      expect(h.count("refresh") - before).toBe(1);
      h.deliverBroadcasts();
      expect(await next).toBe("ok");
      expect(h.count("refresh") - before).toBe(1);
      expect(second.snapshot()?.refresh_generation).toBe(2);
      expect(JSON.parse(h.storage.getItem(`${prefix}-refresh-completed`)!)).toEqual({ ...receipt, generation: receiptGeneration });
      if (receiptGeneration > 2) {
        vi.useFakeTimers();
        try {
          h.setGeneration(3); const recovery = second.refresh(second.snapshot());
          await vi.advanceTimersByTimeAsync(1_000);
          expect(await recovery).toBe("ok");
          expect(h.count("refresh") - before).toBe(2);
          expect(second.snapshot()?.refresh_generation).toBe(3);
          expect(JSON.parse(h.storage.getItem(`${prefix}-refresh-completed`)!)).toEqual({ ...receipt, generation: 3 });
        } finally { vi.useRealTimers(); }
      }
      h.session.dispose(); second.dispose();
    });
    it("recovers the same operation when a completed publication is unavailable", async () => {
      vi.useFakeTimers();
      const h = sessionHarness(realm); const second = h.make();
      await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      const before = h.count("refresh"); h.setGeneration(2); h.delayBroadcasts();
      await h.session.refresh(h.session.snapshot());
      const next = second.refresh(second.snapshot());
      await vi.advanceTimersByTimeAsync(1_000);
      expect(h.count("refresh") - before).toBe(2);
      expect(await next).toBe("ok");
      const requests = h.sent.filter((r) => r.path.endsWith("refresh"));
      expect(requests[requests.length - 1].body.request_id).toBe(requests[requests.length - 2].body.request_id);
      expect(second.snapshot()?.refresh_generation).toBe(2);
      expect(JSON.parse(h.storage.getItem(`${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`)!)).toEqual({
        realm, context_id: CONTEXT, epoch: 2, session_id: access().session_id, generation: 2, request_id: requests[requests.length - 1].body.request_id,
      });
      h.session.dispose(); second.dispose(); vi.useRealTimers();
    });
    it("a forged higher generation cannot indefinitely suppress authenticated refresh", async () => {
      vi.useFakeTimers();
      const h = sessionHarness(realm); await h.establishSession();
      const receiptKey = `${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`;
      const request_id = newBrowserOperationId();
      h.storage.setItem(receiptKey, JSON.stringify({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 2 ** 40, request_id }));
      h.setGeneration(2); const before = h.count("refresh");
      const next = h.session.refresh(h.session.snapshot());
      await vi.advanceTimersByTimeAsync(1_000);
      expect(h.count("refresh") - before).toBe(1);
      expect(await next).toBe("ok");
      expect(h.sent[h.sent.length - 1].body.request_id).toBe(request_id);
      expect(h.session.snapshot()?.refresh_generation).toBe(2); // server, never the forged generation
      expect(JSON.parse(h.storage.getItem(receiptKey)!)).toEqual({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 2, request_id });
      h.setGeneration(3);
      expect(await h.session.refresh(h.session.snapshot())).toBe("ok");
      expect(h.count("refresh") - before).toBe(2);
      h.session.dispose(); vi.useRealTimers();
    });
    it("retries a lost authenticated receipt recovery with its persisted ID", async () => {
      vi.useFakeTimers();
      const h = sessionHarness(realm); await h.establishSession();
      const receiptKey = `${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`;
      const request_id = newBrowserOperationId();
      h.storage.setItem(receiptKey, JSON.stringify({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 2 ** 40, request_id }));
      h.queue(() => Promise.reject(new TypeError("Offline")));
      const owner = h.session.snapshot(); const recovery = h.session.refresh(owner);
      await vi.advanceTimersByTimeAsync(1_000);
      expect(await recovery).toBe("unreachable"); expect(h.session.snapshot()).toEqual(owner);
      expect(h.pending("refresh").request_id).toBe(request_id);
      h.setGeneration(2);
      expect(await h.session.refresh(owner)).toBe("ok");
      const requests = h.sent.filter((r) => r.path.endsWith("refresh"));
      expect(requests.slice(-2).every((r) => r.body.request_id === request_id)).toBe(true);
      expect(h.pending("refresh")).toBeNull();
      expect(JSON.parse(h.storage.getItem(receiptKey)!)).toEqual({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 2, request_id });
      h.session.dispose(); vi.useRealTimers();
    });
    it.each([
      { session_id: "44444444-4444-4444-8444-444444444444" },
      { context_id: "44444444-4444-4444-8444-444444444444" },
      { epoch: 3 }, { realm: realm === "user" ? "admin" : "user" },
    ])("retires an unrelated completed receipt before HTTP (%j)", async (mismatch) => {
      const h = sessionHarness(realm); await h.establishSession();
      const receiptKey = `${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`;
      const request_id = newBrowserOperationId();
      h.storage.setItem(receiptKey, JSON.stringify({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 2 ** 40, request_id, ...mismatch }));
      h.queue(async () => {
        expect(h.storage.getItem(receiptKey)).toBeNull();
        return json(access(2));
      });
      expect(await h.session.refresh(h.session.snapshot())).toBe("ok");
      expect(h.sent[h.sent.length - 1].body.request_id).not.toBe(request_id);
      expect(h.session.snapshot()?.refresh_generation).toBe(2);
      h.session.dispose();
    });
    it("retires receipts on logout and before adopting a new sign-in", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      const receiptKey = `${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`;
      const old = h.storage.getItem(receiptKey)!; expect(old).not.toBeNull();
      await h.session.logout();
      expect(h.storage.getItem(receiptKey)).toBeNull();
      h.storage.setItem(receiptKey, old); // stale storage restored before a different session signs in
      await h.session.beginSignin();
      await h.session.completeSignin(async () => access(0, "new-session", "44444444-4444-4444-8444-444444444444"));
      expect(h.storage.getItem(receiptKey)).toBeNull();
      h.queue(json(access(1, "new-refresh", "44444444-4444-4444-8444-444444444444")));
      expect(await h.session.refresh(h.session.snapshot())).toBe("ok");
      expect(h.session.snapshot()?.access_token).toBe("new-refresh");
      h.session.dispose();
    });
    it("retires a late completed receipt at logout acknowledgement", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      const receiptKey = `${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`;
      const old = h.storage.getItem(receiptKey)!;
      h.queue(async () => { h.storage.setItem(receiptKey, old); return new Response(null, { status: 204 }); });
      await h.session.logout();
      expect(h.pending("logout")).toBeNull();
      expect(h.storage.getItem(receiptKey)).toBeNull();
      h.session.dispose();
    });
    it("publishes a nested replacement session and returns the original envelope", async () => {
      // A factor change nests its session; the coordinator publishes it, then
      // hands the whole answer (codes, generation) back to the one screen that asked.
      const h = sessionHarness(realm); await h.establishSession();
      const envelope = { recovery_codes: ["rc-one"], recovery_generation: "g2",
        session: access(0, "factor-replacement", "44444444-4444-4444-8444-444444444444") };
      const out = await h.session.credentialChange(async () => envelope, (r) => r.session);
      expect(out).toBe(envelope);
      expect(h.session.snapshot()?.access_token).toBe("factor-replacement");
      await expect(h.session.credentialChange(async () => ({ recovery_codes: ["x"] }), (r) => (r as { session?: unknown }).session))
        .rejects.toThrow("Couldn't confirm the change");
      expect(h.session.snapshot()?.access_token).toBe("factor-replacement");
      h.session.dispose();
    });
    it("retires the previous session's receipt on credential replacement", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      await h.session.credentialChange(async () => access(0, "replacement", "44444444-4444-4444-8444-444444444444"));
      expect(h.storage.getItem(`${realm === "user" ? "dm-auth" : "dm-admin-auth"}-refresh-completed`)).toBeNull();
      h.session.dispose();
    });
    it("retains the persisted refresh ID on lost headers and recovers after reopening", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      h.queue(() => Promise.reject(new TypeError("offline")));
      expect(await h.session.refresh(h.session.snapshot())).toBe("unreachable");
      expect(h.pending("refresh")).toEqual({ realm, context_id: CONTEXT, epoch: 2,
        session_id: access().session_id, generation: 1, request_id: expect.any(String) });
      const id = h.pending("refresh").request_id;
      h.session.dispose();
      const second = h.make(); await second.bootstrap();
      const requests = h.sent.filter((r) => r.path.endsWith("refresh"));
      expect(requests.slice(-2).map((r) => r.body.request_id)).toEqual([id, id]);
      expect(second.snapshot()?.session_id).toBe(access().session_id);
      second.dispose();
    });
    it.each([400, 409, 429, 503])("keeps owner and pending on nonterminal %s", async (status) => {
      const h = sessionHarness(realm); await h.establishSession(); const before = h.session.snapshot();
      h.queue(refusal(status)); await h.session.refresh(before);
      expect(h.session.snapshot()).toEqual(before); expect(h.pending("refresh")).not.toBeNull();
      expect(h.boundaryCount).toBe(0); h.session.dispose();
    });
    it("ignores malformed/proxy refresh success and terminal rejection of an ownerless probe preserves drafts", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      h.queue(json({ ...access(), refresh_generation: 1.5 }));
      expect(await h.session.refresh(h.session.snapshot())).toBe("unreachable");
      expect(h.session.snapshot()?.refresh_generation).toBe(1);
      h.session.dispose(); const second = h.make(); h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal());
      await second.bootstrap(); expect(h.boundaryCount).toBe(0); second.dispose();
    });
    it("clears locally before lock wait and sends exactly one concurrent logout", async () => {
      const h = sessionHarness(realm); const second = h.make(); await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      const a = h.session.logout(); const b = second.logout();
      expect(h.session.snapshot()).toBeNull(); expect(second.snapshot()).toBeNull();
      expect(h.pending("logout")).not.toBeNull();
      await Promise.all([a, b]); expect(h.count("logout")).toBe(1);
      expect(h.pending("logout")).toBeNull(); expect(second.state()).toBe("signed_out"); h.session.dispose(); second.dispose();
    });
    /** Storage writes reach another tab late: the first tab's sign-out is on the wire (its answer
     * is up to the caller) when the second, which cannot see it yet, signs out too. */
    async function overlappingLogouts(reply: (init: RequestInit) => Promise<Response>) {
      const h = sessionHarness(realm); await h.establishSession();
      const shared = h.browser.tab(); let hidden: Map<string, string | null> | null = null;
      const second = h.make({ events: shared.events, storage: { ...h.browser.storage,
        getItem: (key: string) => hidden?.has(key) ? hidden.get(key)! : shared.storage.getItem(key),
        setItem: (key: string, value: string) => { hidden?.delete(key); shared.storage.setItem(key, value); },
        removeItem: (key: string) => { shared.storage.removeItem(key); } } as Storage });
      await second.bootstrap(); expect(second.snapshot()).not.toBeNull();
      const keys = realm === "user" ? ["dm-session-boundary", "dm-auth-logout-pending"] : ["dm-admin-session-boundary", "dm-admin-auth-logout-pending"];
      hidden = new Map(keys.map((key) => [key, h.storage.getItem(key)] as const));
      const sent = deferred<void>();
      h.queue(() => { sent.resolve(); return reply(h.sent[h.sent.length - 1].init); });
      const a = h.session.logout(); await sent.promise;
      const first = h.pending("logout").operation_id;
      const b = second.logout();
      expect(h.pending("logout").operation_id).not.toBe(first); // both tabs passed the check
      expect(h.session.snapshot()).toBeNull(); expect(second.snapshot()).toBeNull();
      return { h, second, done: Promise.all([a, b]) };
    }
    const untilAborted = (init: RequestInit) => new Promise<Response>((_resolve, reject) => {
      init.signal!.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    });
    it("sends one logout when a second tab signs out before it can see the first", async () => {
      const answer = deferred<Response>();
      const { h, second, done } = await overlappingLogouts(() => answer.promise);
      expect(h.sent[h.sent.length - 1].init.signal?.aborted).toBe(false);
      answer.resolve(new Response(null, { status: 204 })); await done;
      expect(h.count("logout")).toBe(1); expect(h.pending("logout")).toBeNull();
      expect(h.session.state()).toBe("signed_out"); expect(second.state()).toBe("signed_out");
      h.session.dispose(); second.dispose();
    });
    it("a stalled logout leaves a second tab time to end the session itself", async () => {
      vi.useFakeTimers();
      const { h, second, done } = await overlappingLogouts(untilAborted);
      h.queue(() => new Promise((resolve) => setTimeout(() => resolve(new Response(null, { status: 204 })), 500)));
      await vi.advanceTimersByTimeAsync(4_000); await done;
      expect(h.count("logout")).toBe(2); expect(h.pending("logout")).toBeNull();
      expect(second.state()).toBe("signed_out"); expect(h.session.snapshot()).toBeNull();
      h.session.dispose(); second.dispose();
    });
    it("a blocked browser stays blocked when an earlier logout is answered", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      const sent = deferred<void>();
      h.queue(() => { sent.resolve(); return untilAborted(h.sent[h.sent.length - 1].init); });
      const logout = h.session.logout(); await sent.promise;
      const boundaryKey = realm === "user" ? "dm-session-boundary" : "dm-admin-session-boundary";
      const boundary = h.storage.getItem(boundaryKey)!;
      h.storage.setItem(boundaryKey, "not-a-boundary"); h.session.identity();
      expect(h.session.state()).toBe("capability_blocked");
      h.storage.setItem(boundaryKey, boundary); await logout;
      expect(h.session.state()).toBe("capability_blocked"); h.session.dispose();
    });
    it("a second tab still ends the session when the first tab's logout fails", async () => {
      const h = sessionHarness(realm); const second = h.make(); await Promise.all([h.session.bootstrap(), second.bootstrap()]);
      h.queue(async () => { throw new TypeError("Failed to fetch"); });
      await Promise.all([h.session.logout(), second.logout()]);
      expect(h.count("logout")).toBe(2); expect(h.pending("logout")).toBeNull();
      expect(h.session.snapshot()).toBeNull(); expect(second.state()).toBe("signed_out");
      h.session.dispose(); second.dispose();
    });
    it("fences a delayed body at logout and drains its operation before sign-in", async () => {
      const h = sessionHarness(realm); await h.establishSession();
      const body = deferred<unknown>(); const started = deferred<void>();
      h.queue(async () => { started.resolve(); return { ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: () => body.promise } as Response; });
      const refresh = h.session.refresh(h.session.snapshot()); await started.promise;
      const logout = h.session.logout(); body.resolve(access(2)); await refresh; await logout;
      expect(h.session.snapshot()).toBeNull();
      await h.session.beginSignin();
      expect(h.sent.findIndex((r) => r.path.endsWith("logout"))).toBeLessThan(h.sent.findIndex((r) => r.body.action === "begin_signin"));
      h.session.dispose();
    });
    it("bounds logout including an unavailable lock to four seconds", async () => {
      vi.useFakeTimers(); const h = sessionHarness(realm); await h.establishSession();
      const release = deferred<Response>(); h.queue(() => release.promise);
      const refresh = h.session.refresh(h.session.snapshot()); await Promise.resolve(); await Promise.resolve();
      const logout = h.session.logout(); await vi.advanceTimersByTimeAsync(4_000); await logout;
      expect(h.pending("logout")).not.toBeNull(); expect(h.session.state()).toBe("logout_pending");
      release.resolve(json(access(2))); await refresh; h.session.dispose();
    });
// Replacement is an operation-specific exception, never a global sid/generation bypass.
describe("replacement fences", () => {
  it("accepts generation zero only on a replacement sid and keeps the identity", async () => {
    const h = sessionHarness(realm); await h.establishSession(); const identity = h.session.identity();
    await expect(h.session.credentialChange(async () => access(0))).rejects.toThrow();
    await h.session.credentialChange(async () => access(0, "replacement", "44444444-4444-4444-8444-444444444444"));
    expect(h.session.identity()).toBe(identity); expect(h.session.snapshot()?.access_token).toBe("replacement");
    expect(h.boundaryCount).toBe(0); h.session.dispose();
  });
});

// The answer to a change that replaces the session can be lost after the server saved it.
describe("a credential change with a lost answer", () => {
  const NEW_SID = "44444444-4444-4444-8444-444444444444";
  const change = (session: BrowserSessionCoordinator, send: Parameters<BrowserSessionCoordinator["recoverableChange"]>[0]) =>
    session.recoverableChange(send, PASSWORD_NOT_CHANGED);
  const lost = () => Promise.reject(new TypeError("Failed to fetch"));
  const gone = Object.assign(new Error("Refused"), { status: 401, isApiResponse: true });
  const lastBody = (h: ReturnType<typeof sessionHarness>) => h.sent[h.sent.length - 1].body;

  it("adopts the session the change issued and keeps the identity", async () => {
    for (const failure of [new TypeError("Failed to fetch"), gone, Object.assign(new Error("Down"), { status: 503, isApiResponse: true })]) {
      const h = sessionHarness(realm); await h.establishSession(); const identity = h.session.identity();
      let sentId = "";
      h.queue(json(access(0, "recovered", NEW_SID)));
      await change(h.session, async (_o, _s, id) => {
        sentId = id; expect(h.pending("change").change_id).toBe(id); throw failure;
      });
      expect(lastBody(h).change_id).toBe(sentId);
      expect(lastBody(h).request_id).not.toBe(sentId);
      expect(h.session.snapshot()?.access_token).toBe("recovered");
      expect(h.session.identity()).toBe(identity); expect(h.boundaryCount).toBe(0);
      expect(h.pending("change")).toBeNull(); expect(h.session.changePending()).toBe(false);
      h.session.dispose();
    }
  });
  it("adopts a replacement whose cookie arrived and already rotated", async () => {
    const h = sessionHarness(realm); await h.establishSession();
    h.queue(json(access(1, "rotated", NEW_SID)));
    await change(h.session, lost);
    expect(h.session.snapshot()?.access_token).toBe("rotated"); h.session.dispose();
  });
  it("says the password wasn't changed when the same session goes on", async () => {
    const h = sessionHarness(realm); await h.establishSession(); h.setGeneration(2);
    await expect(change(h.session, lost)).rejects.toThrow(PASSWORD_NOT_CHANGED);
    expect(h.session.snapshot()?.access_token).toBe("access-2");
    expect(h.pending("change")).toBeNull(); h.session.dispose();
  });
  it("keeps the ID while the server can't be reached and settles on a later refresh or load", async () => {
    for (const reload of [false, true]) {
      const h = sessionHarness(realm); await h.establishSession(); const down = new TypeError("Failed to fetch");
      let sentId = "";
      h.queue(() => Promise.reject(down));
      await expect(change(h.session, async (_o, _s, id) => { sentId = id; throw down; })).rejects.toBe(down);
      expect(h.session.changePending()).toBe(true); expect(h.session.state()).toBe("active");
      if (reload) h.session.dispose();
      const session = reload ? h.make() : h.session;
      if (reload) h.queue(json({ context_id: CONTEXT, epoch: 2 }));
      h.queue(json(access(0, "recovered", NEW_SID)));
      if (reload) await session.bootstrap(); else expect(await session.refresh(session.snapshot())).toBe("ok");
      expect(lastBody(h).change_id).toBe(sentId);
      expect(session.snapshot()?.access_token).toBe("recovered"); expect(session.changePending()).toBe(false);
      session.dispose();
    }
  });
  it("never passes on a 401 as a refusal while the change is unsettled", async () => {
    const h = sessionHarness(realm); await h.establishSession(); h.queue(lost);
    const error: unknown = await change(h.session, () => Promise.reject(gone)).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Error); expect(error).not.toHaveProperty("status");
    expect(h.session.changePending()).toBe(true); h.session.dispose();
  });
  it("settles an earlier change before it starts another one", async () => {
    const h = sessionHarness(realm); await h.establishSession(); const ids: string[] = [];
    h.queue(lost);
    await expect(change(h.session, async (_o, _s, id) => { ids.push(id); return lost(); })).rejects.toThrow("Failed to fetch");
    h.queue(json(access(0, "first", NEW_SID)));
    await change(h.session, async (o, _s, id) => {
      ids.push(id); expect(o.access_token).toBe("first");
      return access(0, "second", "55555555-5555-4555-8555-555555555555");
    });
    expect(ids[0]).not.toBe(ids[1]); expect(h.session.snapshot()?.access_token).toBe("second"); h.session.dispose();
  });
  it("returns the answer when it arrives and nothing when only the session was recovered", async () => {
    const h = sessionHarness(realm); await h.establishSession();
    const answered = await h.session.recoverableChange(async () => ({ codes: ["one"], session: access(0, "changed", NEW_SID) }), "Not saved.", (r) => r.session);
    expect(answered?.codes).toEqual(["one"]); expect(h.session.snapshot()?.access_token).toBe("changed");
    h.queue(json(access(0, "recovered", "55555555-5555-4555-8555-555555555555")));
    expect(await h.session.recoverableChange(lost, "Not saved.")).toBeUndefined();
    expect(h.session.snapshot()?.access_token).toBe("recovered"); h.session.dispose();
  });
  it("asks nothing after an answer or a refusal", async () => {
    const h = sessionHarness(realm); await h.establishSession(); const calls = h.sent.length;
    const wrong = Object.assign(new Error("Wrong password"), { status: 400, isApiResponse: true });
    await expect(change(h.session, () => Promise.reject(wrong))).rejects.toBe(wrong);
    await change(h.session, async () => access(0, "changed", NEW_SID));
    expect(h.sent.length).toBe(calls); expect(h.pending("change")).toBeNull(); h.session.dispose();
  });
  it("holds an ordinary refresh until the change is settled", async () => {
    const h = sessionHarness(realm); await h.establishSession(); const calls = h.sent.length;
    const sending = deferred<never>();
    h.queue(json(access(0, "recovered", NEW_SID)));
    const changing = change(h.session, () => sending.promise);
    await vi.waitFor(() => expect(h.session.changePending()).toBe(true));
    const refresh = h.session.refresh(h.session.snapshot());
    expect(h.sent.length).toBe(calls);
    sending.resolve(Promise.reject(new TypeError("Failed to fetch")) as never);
    await changing; await refresh;
    expect(h.sent.slice(calls).every((r) => typeof r.body.change_id === "string")).toBe(true);
    expect(h.session.snapshot()?.access_token).toBe("recovered"); h.session.dispose();
  });
  it("ends the session when the server refuses the credential", async () => {
    const h = sessionHarness(realm); await h.establishSession(); h.noCookie();
    await expect(change(h.session, lost)).rejects.toThrow("Failed to fetch");
    expect(h.session.snapshot()).toBeNull(); expect(h.boundaryCount).toBe(1); h.session.dispose();
  });
});

  });
}
