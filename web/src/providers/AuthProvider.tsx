import type { OwnerProof } from "@/lib/ownerAdmission";
import { QueryClientContext } from "@tanstack/react-query";
import type { SettingsSaveQueue } from "@/components/settings/useSettingsSave";
import { FeatureVisibilityQueue } from "@/lib/settingsSave";
import { operatorFlagValue, resolvedFeatureFlags } from "@/lib/featureFlags";
import { HIDEABLE_FEATURES } from "@/lib/features";
import { browserRecoveryMessage } from "@dossiermd/shared/browserSession";
import { browserSession, BROWSER_STATE_EVENT, BROWSER_BOUNDARY_EVENT } from "@/lib/browserSession";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { liveWorkoutRunning } from "@/lib/liveWorkout";
import { toast } from "sonner";
import {
  api,
  clearTokens,
  hasSession,
  isSessionRejected,
  bootstrapSession,
  REAUTH_NOT_SETTLED,
  SESSION_ENDED_EVENT,
  sessionEpoch,
} from "@/lib/api";
import { useSignOutConfirm } from "@/components/SignOutConfirm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { FAMILY_KEY_UNREADABLE_TITLE } from "@/components/FamilyKeyGate";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import {
  VAULT_LOCKED_EVENT,
  clearDemoSession,
  clearVaultCustody,
  familyKeyState,
  isAwaitingFamilyKey,
  noteNeededKeyEpoch,
  notePendingFamilyKeys,
  restoreVaultCustodyFromReloadShare,
  serverKeyPromptCopy,
  setServerKeyConfirmHandler,
  vaultOpeningSettled,
  type ServerKeyConfirmRequest,
} from "@/lib/vaultCustody";
import { clearUserFormatPreferences, setUserFormatPreferences, setUserMeasurementPrefs, setUserTempUnit } from "@/lib/utils";
import type { Me } from "@/lib/types";

interface AuthContextValue {
  user: Me | null;
  loading: boolean;
  /** A stored session we could NOT verify because the server was unreachable — as opposed to one
   *  the server rejected (which clears the tokens and nulls `user`). Owned here rather than read
   *  off the global offline flag, which any unrelated successful request clears while `user` is
   *  still null — a window that flashed the login screen. */
  sessionUnverified: boolean;
  sessionMessage?: string | null;
  // Returns a 2FA challenge string when the account has 2FA on (caller then prompts for a
  // code and calls completeTwofa), `{ passkey }` when its factor is a passkey (caller then calls
  // completePasskeyFactor); returns null when login completed normally.
  login: (email: string, password: string, proof?: OwnerProof, secretKey?: string | null) => Promise<string | { passkey: string } | null>;
  // The sign-ins with a second step take a signal the page aborts when the person leaves it.
  completeTwofa: (challenge: string, code: string, proof?: OwnerProof, signal?: AbortSignal) => Promise<void>;
  completePasskeyFactor?: (challenge: string, signal?: AbortSignal) => Promise<void>;
  // Returns a challenge when an enrolled second factor is required, as password login does.
  loginWithPasskey: (email?: string, signal?: AbortSignal) => Promise<string | void>;
  logout: () => void;
  refreshUser: () => Promise<void>;
  setFeatureVisibility?: (key: string, visible: boolean) => Promise<boolean>;
  setSettingsFamily?: (family: string | null) => void;
  saveSettingsProfile?: (patch: Parameters<typeof api.updateProfile>[0]) => Promise<Me>;
  settingsFormatQueue?: SettingsSaveQueue;
  /** Stamp before sending a PATCH; shares the /me issuance sequence. */
  beginProfileRequest?: () => number;
  /** Install a confirmed PATCH receipt unless a later issued request was accepted. */
  applyProfileUpdate?: (me: Me, epoch: number, request?: number) => boolean;
}

/** How long a cold start waits to verify the stored session before handing the screen to "Can't
 *  connect" (Retry / Sign out). The /me behind it can be three REQUEST_TIMEOUT_MS requests in a
 *  row — the call, a refresh on its 401, the re-send — and "Checking your session…" sat there for
 *  about 90 s with no way out. The probe keeps running past this; a late answer still swaps the
 *  app in. Twin of Android/iOS `OfflinePolicy.SESSION_DEADLINE_MS`. */
export const SESSION_DEADLINE_MS = 4_000;

// Exported so stories/tests can provide a mock auth context (see .storybook/withApp.tsx)
// without standing up the real provider (which fetches /me). App code uses useAuth().
export const AuthContext = createContext<AuthContextValue | null>(null);

/** What the person checks the shown fingerprint against before trusting a server's keys. */
export const SERVER_KEY_COMPARE_COPY =
  "Ask the person who runs the server for its security key fingerprint. If you run it yourself, its server-fingerprint command prints it. It must match the one below exactly. If it doesn't, or you can't check it, choose Cancel.";

/** Said when the open dialog moves on to another queued request. */
export const SERVER_KEY_NEXT_COPY =
  "A different request is now asking about this server's security keys. Check the fingerprint below again.";

/** How long the answer buttons stay off after a prompt appears (the first one as well as the next
 *  queued request), so a click or key press already on its way, or a double click, cannot answer a
 *  fingerprint nobody has read yet. */
export const SERVER_KEY_REARM_MS = 700;

interface ServerKeyPromptEntry {
  id: number;
  req: ServerKeyConfirmRequest;
  resolve: (accepted: boolean) => void;
}

/** The same key from the same origin: one answer settles them all. */
function sameServerKey(a: ServerKeyConfirmRequest, b: ServerKeyConfirmRequest): boolean {
  return (
    a.origin === b.origin &&
    a.issuerPublicKeyB64 === b.issuerPublicKeyB64 &&
    a.recoverySha256Hex === b.recoverySha256Hex &&
    a.fingerprint === b.fingerprint
  );
}

/** A queued request that asks only about the issuer key (no recovery key: an epoch cached from a
 *  response while the sign-in's prompt was open) is answered by trusting that same issuer: the
 *  pin it would write is the one just written. A refusal still asks it on its own, and a queued
 *  request that ADDS a recovery key always prompts. */
function trustedByAnswer(queued: ServerKeyConfirmRequest, answered: ServerKeyConfirmRequest): boolean {
  return (
    queued.origin === answered.origin &&
    queued.issuerPublicKeyB64 === answered.issuerPublicKeyB64 &&
    queued.recoverySha256Hex === null &&
    queued.fingerprint === null
  );
}

/** The browser's passkey prompt for a sign-in. Leaving the page closes it, and an answer that
 *  comes anyway is not sent. */
async function askForPasskey(options: unknown, signal?: AbortSignal) {
  const webauthn = await import("@simplewebauthn/browser");
  signal?.throwIfAborted();
  const close = () => webauthn.WebAuthnAbortService.cancelCeremony();
  signal?.addEventListener("abort", close);
  try {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const credential = await webauthn.startAuthentication({ optionsJSON: options as any });
    signal?.throwIfAborted();
    return credential;
  } finally {
    signal?.removeEventListener("abort", close);
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [sessionMessage, setSessionMessage] = useState(browserRecoveryMessage(browserSession.state()));
  const [user, setUserState] = useState<Me | null>(null);
  const published = useRef<Me | null>(null);
  const featureQueue = useRef<{ key: string; queue: FeatureVisibilityQueue } | null>(null);
  // hidden_features is account-wide: drain an in-flight write even when its family retires.
  const featureWrites = useRef<Promise<void>>(Promise.resolve());
  const settingsFamily = useRef<string | null>(null);
  const setSettingsFamily = useCallback((family: string | null) => {
    if (settingsFamily.current !== family) {
      featureQueue.current?.queue.retire();
      featureQueue.current = null;
      settingsFamily.current = family;
    }
  }, []);
  // Twins: Android/iOS MainViewModel format queue. In-flight writes also order a remounted card.
  const settingsFormatQueue = useRef<SettingsSaveQueue>({ tail: Promise.resolve() });
  const qc = useContext(QueryClientContext);
  const setUser = useCallback((me: Me | null) => {
    if (!me || me.id !== published.current?.id) {
      featureQueue.current?.queue.retire(); featureQueue.current = null;
    }
    published.current = me;
    setUserState(me);
  }, []);
  const [loading, setLoading] = useState(true);
  const [sessionUnverified, setSessionUnverified] = useState(false);
  const [vaultUnlockOpen, setVaultUnlockOpen] = useState(false);
  const [vaultHasSecretKey, setVaultHasSecretKey] = useState(false);
  const [showVaultSecretKey, setShowVaultSecretKey] = useState(false);
  const [vaultUnlockPassword, setVaultUnlockPassword] = useState("");
  const [vaultUnlockSecretKey, setVaultUnlockSecretKey] = useState("");
  const [vaultUnlockBusy, setVaultUnlockBusy] = useState(false);
  const [vaultUnlockError, setVaultUnlockError] = useState<string | null>(null);
  const vaultUnlockOpenRef = useRef(false);
  /** The family the open prompt was raised for, when the refusal named one. */
  const vaultUnlockFamily = useRef<string | undefined>(undefined);
  const vaultKeysProbeInFlightRef = useRef(false);
  // Server-key confirmations queue: a second request waits for the first to be answered, so
  // neither prompt overwrites the other and every caller gets its own answer.
  const serverKeyQueue = useRef<ServerKeyPromptEntry[]>([]);
  const serverKeyNextId = useRef(0);
  // The entry the answer buttons may answer. An answer applies only to the entry it was rendered
  // for, and only once that entry has been on screen with the controls re-armed.
  const serverKeyArmed = useRef<number | null>(null);
  const [serverKeyArmedId, setServerKeyArmedId] = useState<number | null>(null);
  const [serverKeyPrompt, setServerKeyPrompt] = useState<
    { entry: ServerKeyPromptEntry; followsAnswer: boolean } | null
  >(null);
  const serverKeyTitleRef = useRef<HTMLHeadingElement>(null);
  const armServerKeyPrompt = useCallback((id: number | null) => {
    serverKeyArmed.current = id;
    setServerKeyArmedId(id);
  }, []);
  const answerServerKeyPrompt = useCallback((id: number, accepted: boolean) => {
    const head = serverKeyQueue.current[0];
    if (!head || head.id !== id || serverKeyArmed.current !== id) return;
    // Every queued request for the same key from the same origin takes this answer unasked.
    const answers = (e: ServerKeyPromptEntry) =>
      sameServerKey(e.req, head.req) || (accepted && trustedByAnswer(e.req, head.req));
    const settled = serverKeyQueue.current.filter(answers);
    serverKeyQueue.current = serverKeyQueue.current.filter((e) => !answers(e));
    const next = serverKeyQueue.current[0];
    armServerKeyPrompt(null);
    setServerKeyPrompt(next ? { entry: next, followsAnswer: true } : null);
    for (const e of settled) e.resolve(accepted);
  }, [armServerKeyPrompt]);

  // Every prompt shown, the first included: move focus to the title (so a held key or a click
  // already on its way lands nowhere) and arm the buttons only after a pause.
  const shownServerKeyId = serverKeyPrompt ? serverKeyPrompt.entry.id : null;
  useLayoutEffect(() => {
    if (shownServerKeyId === null) return;
    serverKeyTitleRef.current?.focus();
    const timer = window.setTimeout(() => armServerKeyPrompt(shownServerKeyId), SERVER_KEY_REARM_MS);
    return () => window.clearTimeout(timer);
  }, [shownServerKeyId, armServerKeyPrompt]);

  useEffect(() => {
    setServerKeyConfirmHandler(
      (req) =>
        new Promise<boolean>((resolve) => {
          const entry = { id: ++serverKeyNextId.current, req, resolve };
          serverKeyQueue.current.push(entry);
          if (serverKeyQueue.current.length === 1) {
            setServerKeyPrompt({ entry, followsAnswer: false });
          }
        }),
    );
    return () => {
      setServerKeyConfirmHandler(null);
      const pending = serverKeyQueue.current.splice(0);
      for (const p of pending) p.resolve(false);
    };
  }, [armServerKeyPrompt]);

  const resetVaultUnlockModal = useCallback(() => {
    vaultUnlockOpenRef.current = false;
    vaultKeysProbeInFlightRef.current = false;
    setVaultUnlockOpen(false);
    setVaultHasSecretKey(false);
    setShowVaultSecretKey(false);
    setVaultUnlockPassword("");
    setVaultUnlockSecretKey("");
    setVaultUnlockError(null);
    setVaultUnlockBusy(false);
  }, []);
  // Every /me this provider sends is numbered; a session ending bumps it too. A /me still on the
  // wire for a session that has since ended — a Sign out on the "Can't connect" screen while a
  // slow cold-start probe was running, then a new sign-in — used to land last and put the previous
  // account back on screen. That is gated on the SESSION (api `sessionEpoch`), not the call: a
  // success for the same session applies unless a newer success already has, so a cold start's
  // late 200 is not dropped because a Retry sent after it failed. Only a failure must be latest.
  const probe = useRef(0);
  const appliedSuccess = useRef(0);
  const formatEpoch = useRef(sessionEpoch());
  // True while [logout] ends the session: a sign-out the user asked for is not announced as one
  // that happened to them.
  const signingOut = useRef(false);

  // Apply the account's preferred temperature unit (BBT entry/display + temp-metric default).
  useEffect(() => {
    setUserTempUnit(user?.temperature_unit);
  }, [user?.temperature_unit]);

  // Apply the account's measurement display units (metric/imperial system + glucose country).
  useEffect(() => {
    setUserMeasurementPrefs(user?.unit_system, user?.country);
  }, [user?.unit_system, user?.country]);

  // Stable identity (useCallback): consumers hold this in effect dependency arrays
  // (DemoEntryPage's entry effect, RealtimeBridge), and a per-render identity re-runs
  // those effects on every auth render — DemoEntryPage looped session mints into the
  // rate limit that way, with each re-run cancelling its own redirect.
  const refreshUser = useCallback(async () => {
    const mine = ++probe.current;
    const current = () => mine === probe.current;
    const epoch = sessionEpoch();
    if (formatEpoch.current !== epoch) {
      formatEpoch.current = epoch;
      clearUserFormatPreferences();
      setUser(null);
    }
    const sameSession = () => !signingOut.current && epoch === sessionEpoch();
    let applied = false;
    try {
      await bootstrapSession();
      await restoreVaultCustodyFromReloadShare();
      // A sign-in's session is active before its keys are open: publish nobody until they are.
      await vaultOpeningSettled();
      if (!sameSession()) return;
      if (browserSession.state() === "recovery_pending") {
        setUser(null); setSessionUnverified(false); applied = true; return;
      }
      if (!hasSession()) {
        if (current()) {
          clearUserFormatPreferences();
          setUser(null);
          setSessionUnverified(false);
          applied = true;
        }
        return;
      }
      if (!browserSession.snapshot()) {
        setSessionUnverified(true); applied = true; return;
      }
      try {
        const me = await api.me();
        if (!sameSession() || mine <= appliedSuccess.current) return;
        appliedSuccess.current = mine;
        applied = true;
        if (!me.is_demo) clearDemoSession();
        setUserFormatPreferences(me);
        setUser(me);
        setSessionUnverified(false);
      } catch (e) {
        // Checked BEFORE clearTokens below, which bumps the epoch.
        if (!sameSession() || !current()) return;
        applied = true;
        // ONLY the server may end a session. This used to clear on ANY throw — including the
        // TypeError `fetch` rejects with when the browser is offline — so a cold start on
        // hospital wifi signed the user out, and they then couldn't sign back in.
        if (isSessionRejected(e)) {
          clearTokens();
          clearUserFormatPreferences();
          setUser(null);
          setSessionUnverified(false);
        } else {
          // Keep the session; the app shows "can't connect" with a retry instead of a login
          // screen the user has no network to complete.
          setSessionUnverified(true);
        }
      }
    } finally {
      // The answer that owns the state ends the cold start's "Checking your session…" — not a
      // superseded failure (StrictMode's first mount probe), which would drop to the login screen
      // while the probe that counts is still on the wire.
      if (applied) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  // No answer within SESSION_DEADLINE_MS: show "Can't connect" (Retry / Sign out) and let the
  // probe finish in the background. Only while nothing has answered — any settled probe or an
  // ended session clears `loading` and, with it, this timer.
  useEffect(() => {
    if (!loading) return;
    const deadline = setTimeout(() => {
      setSessionUnverified(true);
      setLoading(false);
    }, SESSION_DEADLINE_MS);
    return () => clearTimeout(deadline);
  }, [loading]);

  // A session ended somewhere other than [logout]: a request whose 401 DossierMD confirmed
  // (api.ts clears the tokens there). Nothing nulled `user` for it, so the app stayed on screen
  // looking signed in while every save failed with "missing bearer token" and lost what was typed.
  // Dropping the user sends ProtectedRoute to the sign-in page; the notice says why.
  useEffect(() => {
    const onEnded = (event: Event) => {
      // The draft is stored once per browser, so a second tab finds it already cleared.
      const workoutLost = (event as CustomEvent<boolean>).detail || liveWorkoutRunning();
      probe.current++;
      clearUserFormatPreferences();
      resetVaultUnlockModal();
      setUser(null);
      setSessionUnverified(false);
      setLoading(false);
      if (!signingOut.current) {
        toast.warning("You've been signed out", {
          id: "session-ended",
          // Someone mid-set may not look at the screen for minutes, so that notice waits for them.
          ...(workoutLost
            ? {
                description: "Your workout in progress was closed and not kept. Sign in again to log it.",
                duration: Infinity,
              }
            : { description: "Sign in again to continue." }),
        });
      }
    };
    window.addEventListener(SESSION_ENDED_EVENT, onEnded);
    return () => {
      window.removeEventListener(SESSION_ENDED_EVENT, onEnded);
      probe.current++;
      appliedSuccess.current = probe.current;
      featureQueue.current?.queue.retire();
      clearUserFormatPreferences();
    };
  }, []);

  // Signing in answers the notice, which would otherwise stay over the working app.
  const signedIn = user !== null;
  useEffect(() => {
    if (signedIn) toast.dismiss("session-ended");
  }, [signedIn]);

  useEffect(() => {
    const onVaultLocked = (event: Event) => {
      const me = published.current;
      if (!me || me.is_demo || signingOut.current) return;
      // A family still waiting for an owner to share its key is not locked: no password opens
      // it, so no password is asked for (components/FamilyKeyGate.tsx says what is happening).
      // Neither is one whose key did not open here, until the family has newer keys or the person asks.
      const detail = (event as CustomEvent<{ family_id?: string; asked?: boolean; expected_key_epoch?: number } | undefined>).detail;
      const lockedFamily = detail?.family_id;
      if (lockedFamily && detail.expected_key_epoch) noteNeededKeyEpoch(lockedFamily, detail.expected_key_epoch);
      if (familyKeyState(lockedFamily) && !detail?.asked) return;
      if (vaultUnlockOpenRef.current || vaultKeysProbeInFlightRef.current) return;
      vaultUnlockFamily.current = lockedFamily;
      vaultUnlockOpenRef.current = true;
      vaultKeysProbeInFlightRef.current = true;
      setVaultUnlockError(null);
      setVaultUnlockOpen(true);
      api
        .vaultKeys()
        .then((vk) => {
          notePendingFamilyKeys(vk);
          const nothingToOpen = !(vk.family_keys ?? []).length && !!(vk.pending_family_keys ?? []).length;
          if (published.current?.id === me.id && (isAwaitingFamilyKey(lockedFamily) || (!lockedFamily && nothingToOpen))) {
            resetVaultUnlockModal();
            return;
          }
          if (published.current?.id === me.id && vaultUnlockOpenRef.current) {
            setVaultHasSecretKey(Boolean(vk.has_secret_key));
            if (vk.has_secret_key) setShowVaultSecretKey(true);
          }
        })
        .catch(() => {})
        .finally(() => {
          vaultKeysProbeInFlightRef.current = false;
        });
    };
    window.addEventListener(VAULT_LOCKED_EVENT, onVaultLocked);
    return () => window.removeEventListener(VAULT_LOCKED_EVENT, onVaultLocked);
  }, []);

  useEffect(() => {
    const boundary = () => { probe.current++; clearUserFormatPreferences(); resetVaultUnlockModal(); setUser(null); setSessionUnverified(false); setLoading(false); };
    const onState = () => {
      setSessionMessage(browserRecoveryMessage(browserSession.state()));
      if (browserSession.state() === "active") void refreshUser();
    };
    window.addEventListener(BROWSER_STATE_EVENT, onState);
    window.addEventListener(BROWSER_BOUNDARY_EVENT, boundary);
    return () => { window.removeEventListener(BROWSER_STATE_EVENT, onState); window.removeEventListener(BROWSER_BOUNDARY_EVENT, boundary); };
  }, [refreshUser]);

  // The three sign-ins below load /me through [refreshUser], not `setUser(await api.me())`. Once
  // the sign-in POST has answered the tokens are stored and this device HOLDS a session; a /me
  // that then couldn't reach DossierMD used to fail the whole sign-in — "Could not sign in" over a
  // saved, valid session, on a form the user had no network to complete. Now it is a cold start's
  // situation: the session is kept unverified and the app shows "Can't connect" with Retry. Twin
  // of Android `MainViewModel.signInFailed` → `openWithoutLiveSession`.
  // Twins: Android/iOS MainViewModel.receiveProfile stamp at issue too. Accept in issuance order;
  // a failed later request does not discard a valid earlier receipt. /me uses the same fence.
  const beginProfileRequest = () => ++probe.current;
  const applyProfileUpdate = (me: Me, epoch: number, request?: number) => {
    if (signingOut.current || epoch !== sessionEpoch() || !published.current || me.id !== published.current.id || request === undefined || request <= appliedSuccess.current) return false;
    appliedSuccess.current = request;
    setUserFormatPreferences(me);
    setUser(me);
    return true;
  };

  // Fresh reads share the issuance fence. Superseded publications get one bounded retry.
  async function readSettingsProfile(owner: string, epoch: number): Promise<Me> {
    for (let attempt = 0; attempt < 2; attempt++) {
      if (signingOut.current || epoch !== sessionEpoch() || published.current?.id !== owner) throw new Error("Settings owner retired");
      const request = beginProfileRequest();
      const me = await api.me();
      if (applyProfileUpdate(me, epoch, request)) return me;
    }
    throw new Error("Profile not confirmed");
  }
  async function saveSettingsProfile(patch: Parameters<typeof api.updateProfile>[0]): Promise<Me> {
    const owner = published.current?.id, epoch = sessionEpoch();
    if (!owner || signingOut.current) throw new Error("Settings owner retired");
    const request = beginProfileRequest();
    const receipt = await api.updateProfile(patch);
    const me = applyProfileUpdate(receipt, epoch, request) ? receipt : await readSettingsProfile(owner, epoch);
    for (const key of Object.keys(patch) as (keyof typeof patch)[]) {
      // ProfileUpdate normalizes an empty timezone to null (native adapters use the same cleared value).
      // The server merges `onboarding`, so the receipt also holds the marks that were not sent.
      const expected = key === "timezone" && patch[key] === "" ? null
        : key === "onboarding" ? { ...me.onboarding, ...patch.onboarding } : patch[key];
      if (key !== "hidden_features" && JSON.stringify(me[key as keyof Me]) !== JSON.stringify(expected)) throw new Error("Preference not confirmed");
    }
    return me;
  }
  function setFeatureVisibility(key: string, visible: boolean): Promise<boolean> {
    const owner = published.current?.id, epoch = sessionEpoch(), family = settingsFamily.current;
    if (!owner || !family) return Promise.reject(new Error("Settings owner retired"));
    const policyInputs = () => JSON.stringify([published.current?.country, published.current?.units]);
    const policyOwner = policyInputs();
    const ownerKey = `${owner}:${epoch}:${family}:${policyOwner}`;
    if (featureQueue.current?.key !== ownerKey) {
      featureQueue.current?.queue.retire();
      featureQueue.current = { key: ownerKey, queue: new FeatureVisibilityQueue({
        current: () => !signingOut.current && epoch === sessionEpoch() && published.current?.id === owner && settingsFamily.current === family && policyInputs() === policyOwner,
        allowed: flag => {
          const scope = ["feature-flags", owner, epoch, family] as const;
          const policy = qc && qc.getQueryState(scope)?.status === "success" ? resolvedFeatureFlags(qc, scope) : undefined;
          return HIDEABLE_FEATURES.some(feature => feature.key === flag) &&
            operatorFlagValue(policy, flag);
        },
        read: async () => (await readSettingsProfile(owner, epoch)).hidden_features ?? [],
        patch: async hidden => (await saveSettingsProfile({ hidden_features: hidden })).hidden_features ?? [],
      }) };
    }
    const queue = featureQueue.current.queue;
    const job = featureWrites.current.then(() => queue.set(key, visible));
    featureWrites.current = job.then(() => {}, () => {});
    return job;
  }

  const login = async (email: string, password: string, proof?: OwnerProof, secretKey?: string | null): Promise<string | { passkey: string } | null> => {
    const cleanSk = secretKey?.trim() || null;
    const res = await api.opaqueLogin({
      email,
      password,
      ...(cleanSk ? { secretKey: cleanSk } : {}),
      proof,
    });
    if ("totp_required" in res && res.totp_required && res.challenge) return res.challenge;
    if ("passkey_required" in res) return { passkey: res.challenge };
    clearUserFormatPreferences();
    setUser(null);
    await refreshUser();
    return null;
  };

  /** The person left the page while the server was still answering: its session is ended before
   *  anybody is published. Asked here and not later, because a sign-in that works leaves the page too. */
  const endLeftSignin = (signal: AbortSignal): never => {
    logout();
    throw signal.reason;
  };
  const unlessLeft = async <T,>(issued: Promise<T>, signal?: AbortSignal): Promise<T> => {
    const result = await issued;
    if (signal?.aborted) endLeftSignin(signal);
    return result;
  };

  const completeTwofa = async (challenge: string, code: string, proof?: OwnerProof, signal?: AbortSignal) => {
    // The key derived at the password step unlocks the vault once the code is accepted; a vault
    // that stays locked fails the sign-in (api.completeOpaqueFactor).
    await api.completeOpaqueFactor(challenge, () => unlessLeft(api.twofaVerify(challenge, code, proof), signal), undefined, signal);
    clearUserFormatPreferences();
    setUser(null);
    await refreshUser();
  };

  // The signed challenge carries the owner lane (`owner_attempt`), so a sign-in link needs no
  // proof here, as /2fa/verify's does not.
  const completePasskeyFactor = async (challenge: string, signal?: AbortSignal) => {
    let answer!: { handle: string; credential: Record<string, unknown> };
    await api.completeOpaqueFactor(challenge, () => unlessLeft(api.passkeyFactorComplete({ challenge, ...answer }), signal), async () => {
      const { handle, options } = await api.passkeyFactorBegin({ challenge });
      const credential = await askForPasskey(options, signal);
      answer = { handle, credential: credential as unknown as Record<string, unknown> };
    }, signal);
    clearUserFormatPreferences();
    setUser(null);
    await refreshUser();
  };

  const loginWithPasskey = async (email?: string, signal?: AbortSignal) => {
    const { handle, options } = await api.passkeyLoginBegin(email);
    const credential = await askForPasskey(options, signal);
    const result = await api.passkeyLoginComplete({ handle, credential });
    if ("totp_required" in result && result.totp_required && result.challenge) return result.challenge;
    if (signal?.aborted) endLeftSignin(signal);
    clearUserFormatPreferences();
    setUser(null);
    await refreshUser();
  };

  const { askSignOut, signOutConfirm } = useSignOutConfirm();
  const logout = () => {
    // Best-effort server-side sign-out: revokes this device's refresh token so the
    // session actually dies (not just locally). Fire-and-forget BEFORE clearing —
    // the call needs the access token; failure (offline, demo) changes nothing.
    signingOut.current = true;
    api.logout().catch(() => {});
    // clearTokens() also drops the device-local copies of decrypted content (the in-progress
    // workout draft, unsaved journal entries) — signing out must not leave medical data on a
    // shared browser.
    signingOut.current = false;
    // A /me still on the wire is for the session just ended. And clear "unverified" too: left
    // set, the "Can't connect" screen stayed up, so its Sign out button did nothing visible.
    probe.current++;
    clearUserFormatPreferences();
    resetVaultUnlockModal();
    void clearVaultCustody();
    setUser(null);
    setSessionUnverified(false);
  };

  const onUnlockVaultSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!user?.email || vaultUnlockBusy || !vaultUnlockPassword) return;
    setVaultUnlockBusy(true);
    setVaultUnlockError(null);
    try {
      const sk =
        (vaultHasSecretKey || showVaultSecretKey) && vaultUnlockSecretKey.trim()
          ? vaultUnlockSecretKey.trim()
          : null;
      const { settled } = await api.unlockVaultInPlace({
        email: user.email,
        password: vaultUnlockPassword,
        secretKey: sk,
      });
      const unreadable = familyKeyState(vaultUnlockFamily.current) === "unreadable";
      resetVaultUnlockModal();
      if (unreadable) toast.warning(FAMILY_KEY_UNREADABLE_TITLE);
      else toast.success("Vault unlocked");
      // Unlocked, but the password check could not be confirmed with the server: say so.
      if (!settled) toast.warning(REAUTH_NOT_SETTLED);
      void qc?.invalidateQueries();
    } catch (err) {
      setVaultUnlockError(
        err instanceof Error ? err.message : "Could not unlock your vault. Please try again.",
      );
    } finally {
      setVaultUnlockBusy(false);
    }
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        sessionUnverified,
        sessionMessage,
        login,
        completeTwofa,
        completePasskeyFactor,
        loginWithPasskey,
        logout,
        refreshUser,
        applyProfileUpdate,
        beginProfileRequest,
        saveSettingsProfile,
        settingsFormatQueue: settingsFormatQueue.current,
        setFeatureVisibility,
        setSettingsFamily,
      }}
    >
      {children}
      {signOutConfirm}
      <Dialog
        open={Boolean(user && !user.is_demo && vaultUnlockOpen)}
        onOpenChange={(open) => {
          if (!open && !vaultUnlockBusy) resetVaultUnlockModal();
        }}
      >
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Unlock your encrypted vault</DialogTitle>
            <DialogDescription>
              Enter your password to unlock your encryption keys for this browser tab. Your password is never sent to the server.
            </DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={onUnlockVaultSubmit}>
            <Field label="Password" htmlFor="vault-unlock-password">
              <Input
                id="vault-unlock-password"
                type="password"
                autoComplete="current-password"
                required
                value={vaultUnlockPassword}
                onChange={(e) => setVaultUnlockPassword(e.target.value)}
              />
            </Field>
            {vaultHasSecretKey || showVaultSecretKey ? (
              <Field label="Secret Key" htmlFor="vault-unlock-secret-key">
                <Input
                  id="vault-unlock-secret-key"
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
                  className="font-mono text-xs uppercase"
                  value={vaultUnlockSecretKey}
                  onChange={(e) => setVaultUnlockSecretKey(e.target.value)}
                />
              </Field>
            ) : (
              <div className="text-right">
                <button
                  type="button"
                  onClick={() => setShowVaultSecretKey(true)}
                  className="text-xs text-muted-foreground hover:text-foreground underline"
                >
                  Use a Secret Key
                </button>
              </div>
            )}
            <FormError message={vaultUnlockError} />
            <div className="flex flex-wrap justify-between gap-2">
              <Button
                type="button"
                variant="ghost"
                disabled={vaultUnlockBusy}
                onClick={() => askSignOut(() => {
                  resetVaultUnlockModal();
                  logout();
                })}
              >
                Sign out
              </Button>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="outline"
                  disabled={vaultUnlockBusy}
                  onClick={() => resetVaultUnlockModal()}
                >
                  Later
                </Button>
                <Button type="submit" disabled={vaultUnlockBusy || !vaultUnlockPassword}>
                  {vaultUnlockBusy && <Spinner decorative className="size-4 text-primary-foreground" />}
                  Unlock vault
                </Button>
              </div>
            </div>
          </form>
        </DialogContent>
      </Dialog>
      <Dialog
        open={Boolean(serverKeyPrompt)}
        onOpenChange={(open) => {
          if (!open && serverKeyPrompt) answerServerKeyPrompt(serverKeyPrompt.entry.id, false);
        }}
      >
        <DialogContent
          className="sm:max-w-md"
          // Focus starts on the title, not on an answer button, while the buttons are still off.
          onOpenAutoFocus={(e) => { e.preventDefault(); serverKeyTitleRef.current?.focus(); }}
        >
          <DialogHeader>
            <DialogTitle ref={serverKeyTitleRef} tabIndex={-1} className="focus:outline-none">
              {serverKeyPromptCopy(serverKeyPrompt?.entry.req.reason, serverKeyPrompt?.entry.req.origin ?? "").title}
            </DialogTitle>
            <DialogDescription>
              {serverKeyPromptCopy(serverKeyPrompt?.entry.req.reason, serverKeyPrompt?.entry.req.origin ?? "").body}
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-4">
            {/* Stays mounted so it is announced; a fresh node per request re-announces it. */}
            <p role="status" className="text-sm font-medium empty:hidden" data-testid="server-key-next">
              {serverKeyPrompt?.followsAnswer && (
                <span key={serverKeyPrompt.entry.id}>{SERVER_KEY_NEXT_COPY}</span>
              )}
            </p>
            <p className="text-sm">{SERVER_KEY_COMPARE_COPY}</p>
            <div
              className="rounded-md border border-border bg-muted/50 p-3 font-mono text-xs break-all select-all"
              aria-label="Server key fingerprint"
              data-testid="server-key-fingerprint"
            >
              {serverKeyPrompt?.entry.req.fingerprint ?? serverKeyPrompt?.entry.req.issuerPublicKeyB64}
            </div>
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={!serverKeyPrompt || serverKeyArmedId !== serverKeyPrompt.entry.id}
                onClick={() => serverKeyPrompt && answerServerKeyPrompt(serverKeyPrompt.entry.id, false)}
              >
                Cancel
              </Button>
              <Button
                type="button"
                disabled={!serverKeyPrompt || serverKeyArmedId !== serverKeyPrompt.entry.id}
                onClick={() => serverKeyPrompt && answerServerKeyPrompt(serverKeyPrompt.entry.id, true)}
              >
                Trust this server
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
