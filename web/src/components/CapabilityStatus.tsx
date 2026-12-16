import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { eeWeb } from "#extension/web";
import { LEGACY_LINK_RETIRED } from "@/lib/authMessages";
import { CAPABILITY_LOST_MEMORY, type CapabilityPurpose } from "@/lib/capabilityTransport";
import type { Capability } from "@/lib/useCapability";

/**
 * The ONE non-ready view of a mailed-link landing: opening, an explicit Retry after a
 * failed open (never automatic; enabled once the canonical wait passes), the page's own
 * unavailable copy, the lost-memory copy when the page was not opened from its link, and the
 * retired-format copy with a tokenless way to get a new link — never an automatic
 * resend, and nothing derived from the old link.
 * Pages wrap it in their own shell and render their content only when `cap.status` is "ready".
 */
export function CapabilityStatus({ cap, unavailable }: { cap: Capability; unavailable: ReactNode }) {
  if (cap.status === "captured" || cap.status === "opening") {
    return (
      <div className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground" role="status">
        <Spinner decorative className="size-4 text-primary" />
        Opening your link…
      </div>
    );
  }
  if (cap.status === "retryable") {
    return (
      <div className="space-y-3">
        <FormError message={cap.message} />
        <Button type="button" onClick={cap.retry} disabled={!cap.canRetry}>
          {cap.retryLabel}
        </Button>
      </div>
    );
  }
  if (cap.status === "missing") return <p className="text-sm text-muted-foreground">{CAPABILITY_LOST_MEMORY}</p>;
  if (cap.status === "retired") {
    return (
      <div className="space-y-2 text-sm text-muted-foreground" role="status">
        <p>{LEGACY_LINK_RETIRED}</p>
        <RetiredRecovery purpose={cap.purpose} />
      </div>
    );
  }
  return <>{unavailable}</>;
}

const LINK = "font-medium text-primary hover:underline";

/** How to get a fresh link for a retired format. Reset pages render their own request link. */
function RetiredRecovery({ purpose }: { purpose: CapabilityPurpose }) {
  switch (purpose) {
    case "reset":
      return null;
    case "signin":
      return <p>Sign in with your password, or <Link to="/login" className={LINK}>request a new sign-in link</Link>.</p>;
    case "verify_email":
      return <p><Link to="/login" className={LINK}>Sign in</Link> to get a new confirmation code.</p>;
    case "support":
      if (!eeWeb.ContactLink) return <p>Reply from your newest email from us.</p>;
      return <p>Reply from your newest email from us, or <eeWeb.ContactLink className={LINK}>contact us again</eeWeb.ContactLink>.</p>;
    default:
      return <p>Ask the person who sent it to send you a new link.</p>;
  }
}
