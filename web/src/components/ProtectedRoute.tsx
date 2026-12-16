import { useState } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { CloudOff, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { LoadingScreen } from "@/components/ui/feedback";
import { safeAppPath } from "@/lib/returnDestinations";
import { useAuth } from "@/providers/AuthProvider";

/** Where sign-in returns to: the path, plus only the query the return-destination policy keeps
 *  (e.g. the AI-assistant consent page's `?request=`). Anything the policy refuses falls back to
 *  the bare path, as before. */
export function returnTarget(pathname: string, search: string, origin = window.location.origin): string {
  if (!search) return pathname;
  const safe = safeAppPath(pathname + search, origin);
  return safe.split(/[?#]/, 1)[0] === pathname ? safe : pathname;
}

export function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, loading, sessionUnverified, sessionMessage, refreshUser, logout } = useAuth();
  const location = useLocation();

  if (loading) return <LoadingScreen label="Checking your session…" />;
  // A stored session we couldn't verify because the server is unreachable. Bouncing to /login
  // would be wrong twice over: the session may be perfectly valid, and signing in needs the
  // network we haven't got. Twin of the mobile `UnreachableScreen`.
  if (!user && sessionUnverified) {
    return <UnreachableScreen message={sessionMessage} onRetry={refreshUser} onSignOut={logout} />;
  }
  if (!user) return <Navigate to="/login" replace state={{ from: returnTarget(location.pathname, location.search) }} />;
  return <>{children}</>;
}

function UnreachableScreen({
  onRetry,
  onSignOut,
  message,
}: {
  message?: string | null;
  onRetry: () => Promise<void>;
  onSignOut: () => void;
}) {
  const [retrying, setRetrying] = useState(false);
  const [failed, setFailed] = useState(false);

  // Without the pending/failed states a retry that fails again changes nothing observable —
  // the same screen, the same button — and reads as a broken button.
  const retry = async () => {
    setRetrying(true);
    setFailed(false);
    try {
      await onRetry();
      setFailed(true); // still here ⇒ still unverified
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 p-8 text-center">
      <div className="flex size-16 items-center justify-center rounded-full bg-secondary">
        <CloudOff className="size-8 text-primary" aria-hidden="true" />
      </div>
      <h1 className="text-xl font-semibold">Can&rsquo;t connect</h1>
      <p className="max-w-sm text-sm text-muted-foreground">
        {message ?? <>Can&rsquo;t reach DossierMD. You may be offline — check your connection and try again.
        You&rsquo;re still signed in.</>}
      </p>
      {failed && !retrying && (
        <p role="status" className="text-sm text-muted-foreground">
          Still can&rsquo;t reach the server.
        </p>
      )}
      <Button onClick={retry} disabled={retrying}>
        {retrying && <Loader2 className="mr-2 size-4 animate-spin" aria-hidden="true" />}
        {retrying ? "Connecting…" : "Try again"}
      </Button>
      {/* A session pointed at a host that is permanently gone would otherwise be a dead end. */}
      <Button variant="ghost" onClick={onSignOut}>
        Sign out
      </Button>
    </div>
  );
}
