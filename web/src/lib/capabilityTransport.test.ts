import { afterEach, describe, expect, it, vi } from "vitest";
import { createCapabilityMemory, type OpenPost } from "@/bootstrap/capability";
import { parseAuthRetry } from "./authMessages";
import { CAPABILITY_LANDINGS, captureAndClear, captureCapability, captureRescue, isCapabilityUnavailable, isRetiredCapability, RESCUE_LANDING, type CapturedCapability } from "./capabilityTransport";

const at = (url: string) => {
  const parsed = new URL(url, "https://app.test");
  return { pathname: parsed.pathname, search: parsed.search, hash: parsed.hash };
};

describe("captureRescue", () => {
  it("takes only a lone fragment token on its own landing", () => {
    expect(RESCUE_LANDING).toBe("/secure-account");
    expect(captureRescue(at("/secure-account#token=sentinel"))).toEqual({ token: "sentinel" });
    expect(captureRescue(at("/secure-account/#token=sentinel"))).toEqual({ token: "sentinel" });
  });
  it("leaves other paths and a tokenless landing alone", () => {
    expect(captureRescue(at("/reset#token=sentinel"))).toBeNull();
    expect(captureRescue(at("/secure-account"))).toBeNull();
  });
  it.each(["/secure-account?token=sentinel", "/secure-account?token=a#token=b", "/secure-account#token=a&extra=b", "/secure-account#token=a&token=b", "/secure-account#token=%E0%A4%A"])(
    "clears %s with no authority", (url) => { expect(captureRescue(at(url))).toEqual({ token: null }); });
  it("bounds the token like every other landing", () => {
    expect(captureRescue(at(`/secure-account#token=${"a".repeat(4097)}`))).toEqual({ token: null });
  });
});

describe("captureCapability: the ten landings", () => {
  const live = (url: string) => captureCapability(at(url)) as CapturedCapability | null;

  it.each(Object.entries(CAPABILITY_LANDINGS).filter(([, path]) => path !== "/signin-link"))(
    "%s mail lands on %s with the fragment token", (purpose, path) => {
      expect(captureCapability(at(`${path}#token=sentinel`))).toEqual({ purpose, token: "sentinel", cleanPath: path });
    });

  it("captures sign-in mail on /login and lands on the tokenless sign-in page", () => {
    expect(captureCapability(at("/login#token=sentinel"))).toEqual({
      purpose: "signin", token: "sentinel", cleanPath: "/signin-link",
    });
  });

  it("keeps the prepare-mode reset query link", () => {
    expect(captureCapability(at("/reset?token=x-sentinel"))).toEqual({ purpose: "reset", token: "x-sentinel", cleanPath: "/reset", queryReset: true });
    expect(live("/reset?token=")?.token).toBeNull();
    expect(live("/reset?token=a&utm=b")?.token).toBeNull();
  });

  it("reads the new proof-only invitation fragment with its hints, and without them", () => {
    const id = "11111111-1111-4111-8111-111111111111";
    expect(captureCapability(at(`/accept-invite#token=p-sentinel&challenge_id=${id}&mode=existing`))).toEqual({
      purpose: "invite", token: "p-sentinel", cleanPath: "/accept-invite",
      invite: { challengeId: id, mode: "existing" },
    });
    expect(captureCapability(at("/accept-invite#token=p-sentinel"))).toEqual({ purpose: "invite", token: "p-sentinel", cleanPath: "/accept-invite" });
    const gk = " graduationKeyBase64Url_1234567890abcdef ".trim();
    expect(captureCapability(at(`/accept-invite#token=p-sentinel&gk=${gk}`))).toEqual({
      purpose: "invite", token: "p-sentinel", cleanPath: "/accept-invite", clientKey: gk,
    });
  });

  it("extracts #token=...&k=... on report/document shares and never sends k to /capabilities/open", async () => {
    const k = "shareKeyBase64Url_1234567890abcdef";
    const captured = captureCapability(at(`/report#token=r-sentinel&k=${k}`));
    expect(captured).toEqual({
      purpose: "report", token: "r-sentinel", cleanPath: "/report", clientKey: k,
    });
    const post = vi.fn<OpenPost>(async () => ({
      handle: "held",
      expires_at: new Date(Date.now() + 600_000).toISOString(),
    }));
    const owner = createCapabilityMemory(captured!, post);
    await owner.open();
    expect(post).toHaveBeenCalledOnce();
    expect(post.mock.calls[0].slice(0, 2)).toEqual(["/capabilities/open", { purpose: "report", token: "r-sentinel" }]);
    expect(JSON.stringify(owner.snapshot())).not.toContain(k);
    expect(owner.clientKey()).toBe(k);
    owner.clear();
    expect(owner.clientKey()).toBeNull();
  });

  it.each([
    ["duplicate keys", "/report#token=a&token=b"],
    ["bad percent encoding", "/report#token=%E0%A4%A"],
    ["unknown fragment keys", "/report#token=a&extra=b"],
    ["a non-UUID challenge hint", "/accept-invite#token=a&challenge_id=nope"],
    ["an unknown mode hint", "/accept-invite#token=a&mode=other"],
    ["over 4,096 UTF-8 bytes", `/report#token=${"a".repeat(4097)}`],
    ["2,049 two-byte characters", `/report#token=${encodeURIComponent("é".repeat(2049))}`],
  ])("clears %s and lands with no authority", (_, url) => {
    const captured = live(url);
    expect(isRetiredCapability(captured)).toBe(false);
    expect(captured?.token).toBeNull();
    expect(captured?.cleanPath).not.toMatch(/token|sentinel|\?|#/);
  });

  it("accepts exactly 4,096 ASCII bytes", () => {
    expect(live(`/report#token=${"a".repeat(4096)}`)?.token).toHaveLength(4096);
  });

  it("clears a secret on a path no landing owns and requests nothing; leaves other URLs alone", () => {
    expect(captureCapability(at("/people#token=stray"))).toEqual({ purpose: null, token: null, cleanPath: "/people" });
    expect(captureCapability(at("/people#view"))).toBeNull();
    expect(captureCapability(at("/report"))).toBeNull();
    expect(captureCapability(at("/login?email=a%40example.com"))).toBeNull();
  });

  it("replaces history synchronously with a null state and the tokenless path", () => {
    const replace = vi.fn();
    captureAndClear(at("/gift/g-sentinel"), replace);
    expect(replace).toHaveBeenCalledExactlyOnceWith(null, "", "/gift");
    const untouched = vi.fn();
    expect(captureAndClear(at("/people"), untouched)).toBeNull();
    expect(untouched).not.toHaveBeenCalled();
  });

  it("recognises only the capability route's own refusal as unavailable", () => {
    expect(isCapabilityUnavailable({ status: 404, detail: { code: "capability_unavailable" } })).toBe(true);
    expect(isCapabilityUnavailable({ status: 404, detail: "Not Found" })).toBe(false);
    expect(isCapabilityUnavailable(new TypeError("x"))).toBe(false);
  });
});

describe("retired link formats", () => {
  const RETIRED: ReadonlyArray<readonly [string, string, string]> = [
    ["/report/r-sentinel", "report", "/report"],
    ["/report/r-sentinel/", "report", "/report"],
    ["/s/d-sentinel?pw=pw-sentinel", "document", "/share"],
    ["/gift/g-sentinel", "gift", "/gift"],
    ["/intake/i-sentinel", "intake", "/intake"],
    ["/report/p-sentinel#token=f-sentinel", "report", "/report"],
    ["/intake?token=i-sentinel", "intake", "/intake"],
    ["/verify-email?token=v-sentinel", "verify_email", "/verify-email"],
    ["/verify-email?token=", "verify_email", "/verify-email"],
    ["/confirm-sender?token=c-sentinel", "sender_confirmation", "/confirm-sender"],
    ["/contact/thread?token=t-sentinel", "support", "/contact/thread"],
    ["/accept-invite?token=o-sentinel", "invite", "/accept-invite"],
    ["/accept-invite?%74oken=o-sentinel", "invite", "/accept-invite"],
    ["/accept-invite?invite%5ftoken=o-sentinel", "invite", "/accept-invite"],
    ["/report?token=q-sentinel", "report", "/report"],
    ["/report?token=a-sentinel&token=b-sentinel", "report", "/report"],
    ["/report?pw=pw-sentinel", "report", "/report"],
    ["/reset?token=q-sentinel#token=f-sentinel", "reset", "/reset"],
    ["/login?token=old-sentinel#token=new-sentinel", "signin", "/signin-link"],
    ["/accept-invite#invite_token=o-sentinel", "invite", "/accept-invite"],
    ["/accept-invite#invite_token=o-sentinel&challenge_id=11111111-1111-4111-8111-111111111111&proof_token=p-sentinel&mode=create", "invite", "/accept-invite"],
    ["/accept-invite#token=o-sentinel&challenge_id=11111111-1111-4111-8111-111111111111&proof_token=p-sentinel", "invite", "/accept-invite"],
    ["/accept-invite#proof_token=p-sentinel", "invite", "/accept-invite"],
    ["/signin-link#token=s-sentinel", "signin", "/signin-link"],
  ];

  it.each(RETIRED)("erases and refuses %s without exchanging authority", async (url, purpose, cleanPath) => {
    const replace = vi.fn();
    const post = vi.fn<OpenPost>();
    const captured = captureAndClear(at(url), replace);
    expect(replace).toHaveBeenCalledExactlyOnceWith(null, "", cleanPath);
    expect(captured).toEqual({ status: 410, code: "legacy_link_retired", purpose, cleanPath });
    expect(JSON.stringify(captured)).not.toMatch(/sentinel/);
    const owner = createCapabilityMemory(captured!, post);
    expect(owner.snapshot().status).toBe("retired");
    await owner.open();
    await owner.retryOpen();
    expect(post).not.toHaveBeenCalled();
    expect(owner.resendProof()).toBeNull();
    await expect(owner.withHandle(async () => "x")).rejects.toMatchObject({ status: 404 });
    await expect(owner.withResetToken(async () => "x")).rejects.toMatchObject({ status: 404 });
    expect(JSON.stringify(owner.snapshot())).not.toMatch(/sentinel/);
    owner.clear();
    expect(owner.snapshot().status).toBe("retired");
  });

  it("does not mistake modern fragments for retired ones", () => {
    for (const path of Object.values(CAPABILITY_LANDINGS).filter((p) => p !== "/signin-link")) {
      expect(isRetiredCapability(captureCapability(at(`${path}#token=sentinel`)))).toBe(false);
    }
    expect(isRetiredCapability(captureCapability(at("/accept-invite#token=p&challenge_id=11111111-1111-4111-8111-111111111111&mode=create")))).toBe(false);
  });
});

describe("createCapabilityMemory", () => {
  afterEach(() => vi.useRealTimers());
  const ok = { handle: "held", expires_at: "2026-10-16T12:10:00Z" };

  it("clears history before a single exchange, including concurrent subscribers", async () => {
    const order: string[] = [];
    const replace = vi.fn(() => order.push("clear"));
    const post = vi.fn<OpenPost>(async () => {
      order.push("post");
      return { handle: "held", expires_at: new Date(Date.now() + 600_000).toISOString() };
    });
    const captured = captureAndClear({ pathname: "/report", search: "", hash: "#token=sentinel" }, replace);
    expect(replace).toHaveBeenCalledWith(null, "", "/report");
    const owner = createCapabilityMemory(captured!, post);
    await Promise.all([owner.open(), owner.open()]);
    expect(order).toEqual(["clear", "post"]);
    expect(post).toHaveBeenCalledOnce();
    expect(post.mock.calls[0].slice(0, 2)).toEqual(["/capabilities/open", { purpose: "report", token: "sentinel" }]);
    expect(owner.snapshot().status).toBe("ready");
    expect(JSON.stringify(owner.snapshot())).not.toMatch(/sentinel|held/);
    expect(await owner.withHandle(async (handle) => handle)).toBe("held");
  });

  it.each([429, 503, "lost-response"] as const)("explicitly retries open after %s", async (failure) => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const error = failure === "lost-response"
      ? new TypeError("synthetic network loss")
      : new CapabilityOpenError(failure, undefined, parseAuthRetry("5", null, Date.now() / 1000), 0);
    const post = vi.fn<OpenPost>().mockRejectedValueOnce(error).mockResolvedValueOnce(ok);
    const captured = captureAndClear({ pathname: "/report", search: "", hash: "#token=sentinel" }, vi.fn());
    const owner = createCapabilityMemory(captured!, post);
    await owner.open();
    expect(owner.snapshot().status).toBe("retryable");
    await owner.open(); // a remount is not an explicit Retry
    expect(post).toHaveBeenCalledTimes(1);
    if (failure !== "lost-response") {
      await owner.retryOpen(); // before the receipt-anchored wait: nothing is sent
      expect(post).toHaveBeenCalledTimes(1);
    }
    await vi.advanceTimersByTimeAsync(5000);
    expect(post).toHaveBeenCalledTimes(1); // the wait passing never submits by itself
    await Promise.all([owner.retryOpen(), owner.retryOpen()]);
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1].slice(0, 2)).toEqual(post.mock.calls[0].slice(0, 2));
    expect(owner.snapshot().status).toBe("ready");
    await owner.retryOpen();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("drops the raw input at a terminal 404 and never retries it", async () => {
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const post = vi.fn<OpenPost>().mockRejectedValue(new CapabilityOpenError(404, { code: "capability_unavailable" }, undefined, 0));
    const owner = createCapabilityMemory(captureCapability(at("/report#token=sentinel"))!, post);
    await owner.open();
    expect(owner.snapshot().status).toBe("unavailable");
    await owner.retryOpen();
    expect(post).toHaveBeenCalledOnce();
    await expect(owner.withHandle(async () => "x")).rejects.toMatchObject({ status: 404 });
  });

  it("discards the captured input at exactly 600 seconds, even during a longer wait", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const post = vi.fn<OpenPost>().mockRejectedValueOnce(
      new CapabilityOpenError(429, undefined, parseAuthRetry("900", null, Date.now() / 1000), 0),
    ).mockResolvedValue(ok);
    const owner = createCapabilityMemory(captureCapability(at("/reset#token=sentinel"))!, post);
    await owner.open();
    expect(owner.resendProof()).toBe("sentinel");
    await vi.advanceTimersByTimeAsync(599_999);
    expect(owner.snapshot().status).toBe("retryable");
    await vi.advanceTimersByTimeAsync(1);
    expect(owner.snapshot().status).toBe("unavailable");
    expect(owner.resendProof()).toBeNull();
    await vi.advanceTimersByTimeAsync(400_000);
    await owner.retryOpen();
    expect(post).toHaveBeenCalledOnce();
  });

  it("fences a late answer after clear(), and an expired handle fails the next action", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    let answer!: (value: { handle: string; expires_at: string }) => void;
    const post = vi.fn<OpenPost>(() => new Promise((resolve) => { answer = resolve; }));
    const late = createCapabilityMemory(captureCapability(at("/report#token=sentinel"))!, post);
    const opening = late.open();
    late.clear();
    answer(ok);
    await opening;
    expect(late.snapshot().status).toBe("unavailable");
    await expect(late.withHandle(async () => "x")).rejects.toMatchObject({ status: 404 });

    const owner = createCapabilityMemory(captureCapability(at("/report#token=sentinel"))!,
      async () => ({ handle: "held", expires_at: "2026-10-16T12:01:00Z" }));
    await owner.open();
    expect(await owner.withHandle(async (handle) => handle)).toBe("held");
    vi.setSystemTime(new Date("2026-10-16T12:01:00Z"));
    await expect(owner.withHandle(async () => "x")).rejects.toMatchObject({ detail: { code: "capability_unavailable" } });
  });

  it("a query reset link is direct without any open: one explicit save, dropped after success", async () => {
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const post = vi.fn<OpenPost>().mockRejectedValue(new CapabilityOpenError(409, { code: "reset_prepare_transport" }, undefined, 0));
    const owner = createCapabilityMemory(captureCapability(at("/reset?token=prepare-proof"))!, post);
    expect(owner.snapshot().status).toBe("direct");
    await owner.open();
    expect(owner.snapshot().status).toBe("direct");
    expect(JSON.stringify(owner.snapshot())).not.toContain("prepare-proof");
    await expect(owner.withHandle(async () => "x")).rejects.toMatchObject({ status: 404 });
    // A password-policy refusal keeps the link for the next explicit save.
    await expect(owner.withResetToken(async () => { throw { status: 422 }; })).rejects.toMatchObject({ status: 422 });
    expect(await owner.withResetToken(async (token) => token)).toBe("prepare-proof");
    await expect(owner.withResetToken(async (token) => token)).rejects.toMatchObject({ status: 404 });
    // The query form never opens; prepare's route takes it, enforce's answers 410.
    expect(post).not.toHaveBeenCalled();
  });

  it("an enforce 410 for a query reset link retires it, keeping no token", async () => {
    const post = vi.fn<OpenPost>();
    const owner = createCapabilityMemory(captureCapability(at("/reset?token=enforce-sentinel"))!, post);
    await expect(owner.withResetToken(async () => { throw { status: 410, detail: { code: "legacy_link_retired" } }; }))
      .rejects.toMatchObject({ status: 410 });
    expect(owner.snapshot().status).toBe("retired");
    await expect(owner.withResetToken(async (token) => token)).rejects.toMatchObject({ status: 404 });
    expect(JSON.stringify(owner.snapshot())).not.toContain("enforce-sentinel");
    expect(post).not.toHaveBeenCalled();
  });

  it("a fragment reset link in prepare still learns direct from the open's mode signal", async () => {
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const post = vi.fn<OpenPost>().mockRejectedValue(new CapabilityOpenError(409, { code: "reset_prepare_transport" }, undefined, 0));
    const owner = createCapabilityMemory(captureCapability(at("/reset#token=frag-proof"))!, post);
    expect(owner.snapshot().status).toBe("captured");
    await owner.open();
    expect(owner.snapshot().status).toBe("direct");
    expect(post).toHaveBeenCalledOnce();
  });

  it("a terminal reset refusal retires the direct link; other purposes never go direct", async () => {
    const { CapabilityOpenError } = await import("@/bootstrap/capability");
    const signal = () => Promise.reject(new CapabilityOpenError(409, { code: "reset_prepare_transport" }, undefined, 0));
    const reset = createCapabilityMemory(captureCapability(at("/reset#token=r"))!, signal);
    await reset.open();
    await expect(reset.withResetToken(async () => { throw { status: 400 }; })).rejects.toMatchObject({ status: 400 });
    expect(reset.snapshot().status).toBe("unavailable");
    const report = createCapabilityMemory(captureCapability(at("/report#token=r"))!, signal);
    await report.open();
    expect(report.snapshot().status).toBe("unavailable");
    await expect(report.withResetToken(async () => "x")).rejects.toMatchObject({ status: 404 });
  });

  it("keeps resend evidence only for reset and sign-in", async () => {
    const post: OpenPost = async () => ok;
    for (const [url, kept] of [["/reset#token=s", "s"], ["/login#token=s", "s"], ["/report#token=s", null]] as const) {
      const owner = createCapabilityMemory(captureCapability(at(url))!, post);
      expect(owner.resendProof()).toBe(kept);
      owner.clear();
      expect(owner.resendProof()).toBeNull();
    }
  });
});
