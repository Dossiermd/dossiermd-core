import { browserRecoveryMessage } from "@dossiermd/shared/browserSession";
import { browserSession, BROWSER_BOUNDARY_EVENT, BROWSER_STATE_EVENT } from "@/lib/browserSession";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import {
  api,
  bootstrapSession,
  hasSession,
  isSessionRejected,
  type OperatorChallenge,
  type OperatorPasswordStep,
  sessionIdentity,
} from "@/lib/api";
import type { AdminAccount } from "@/lib/types";

interface AuthState {
  admin: AdminAccount | null;
  loading: boolean;
  sessionUnverified: boolean;
  sessionMessage: string | null;
  identity: number;
  /** Password step: a UV challenge or `enrollment_required`; never a session. */
  login: (email: string, password: string) => Promise<OperatorPasswordStep>;
  /** The verified passkey assertion signs in; only then is `/me` read. */
  completeFactor: (challenge: OperatorChallenge, credential: Record<string, unknown>) => Promise<void>;
  logout: () => void;
  refreshMe: () => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [sessionMessage, setSessionMessage] = useState(browserRecoveryMessage(browserSession.state()));
  const [admin, setAdmin] = useState<AdminAccount | null>(null);
  const [loading, setLoading] = useState(true);

  const [sessionUnverified, setSessionUnverified] = useState(false);
  const [identity, setIdentity] = useState(sessionIdentity());

  const refreshMe = useCallback(async () => {
    const mine = sessionIdentity();
    try {
      await bootstrapSession();
      if (mine !== sessionIdentity()) return;
      if (!hasSession()) { setAdmin(null); setSessionUnverified(false); return; }
      if (!browserSession.snapshot()) { setSessionUnverified(true); return; }
      const result = await api.me();
      if (mine !== sessionIdentity()) return;
      setAdmin(result); setSessionUnverified(false);
    } catch (e) {
      if (mine !== sessionIdentity()) return;
      setSessionUnverified(!isSessionRejected(e));
      if (isSessionRejected(e)) setAdmin(null);
    } finally { if (mine === sessionIdentity()) setLoading(false); }
  }, []);

  useEffect(() => {
    void refreshMe();
  }, [refreshMe]);

  const login = useCallback((email: string, password: string) => api.operatorPassword(email, password), []);
  const completeFactor = useCallback(
    async (challenge: OperatorChallenge, credential: Record<string, unknown>) => {
      await api.operatorFactor(challenge, credential);
      await refreshMe();
    },
    [refreshMe],
  );

  const logout = useCallback(() => {
    void api.logout();
    setAdmin(null); setSessionUnverified(false);
  }, []);

  useEffect(() => {
    const boundary = () => { setIdentity(sessionIdentity()); setAdmin(null); setSessionUnverified(false); setLoading(false); };
    const state = () => { setSessionMessage(browserRecoveryMessage(browserSession.state())); if (browserSession.state() === "active") void refreshMe(); };
    window.addEventListener(BROWSER_BOUNDARY_EVENT, boundary); window.addEventListener(BROWSER_STATE_EVENT, state);
    return () => { window.removeEventListener(BROWSER_BOUNDARY_EVENT, boundary); window.removeEventListener(BROWSER_STATE_EVENT, state); };
  }, [refreshMe]);
  useEffect(() => {
    if (!loading) return;
    const timer = setTimeout(() => { setLoading(false); setSessionUnverified(true); }, 4_000);
    return () => clearTimeout(timer);
  }, [loading]);

  return (
    <Ctx.Provider value={{ admin, loading, sessionUnverified, sessionMessage, identity, login, completeFactor, logout, refreshMe }}>{children}</Ctx.Provider>
  );
}

export function useAuth(): AuthState {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}

/** True if the current admin's role is at least `min` (support < admin < super_admin). */
export function useRoleAtLeast(min: "support" | "admin" | "super_admin"): boolean {
  const { admin } = useAuth();
  const rank: Record<string, number> = { support: 0, admin: 1, super_admin: 2 };
  return !!admin && rank[admin.role] >= rank[min];
}
