import { useState } from "react";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { useLoad } from "@/lib/useLoad";

const PAGE = 50;

type Member = Schemas["AdminOwnerCandidateOut"];

const BLOCKERS: Record<NonNullable<Member["blocker"]>, string> = {
  member_inactive: "This login is deactivated.",
  member_erasure_pending: "This login is being erased.",
  member_demo: "A demo login can't own a family.",
  member_email_unverified: "They have to verify their email address first.",
  member_has_no_key: "They can't open the family's records yet, so they can't be its owner.",
};

/** Families whose logins have no owner among them, and the one way out: make a member the
 * owner. Super admins only; draws nothing while every family has an owner. */
export function OwnerlessFamilies({ refresh }: { refresh: unknown }) {
  const stepUp = useStepUp();
  const [offset, setOffset] = useState(0);
  const { data, loading, error, reload } = useLoad(() => api.ownerlessFamilies(PAGE, offset), [refresh, offset]);
  const [busy, setBusy] = useState(false);

  async function assign(familyId: string, member: Member) {
    setBusy(true);
    try {
      const done = await stepUp(
        "destructive",
        member.membership_id,
        `make ${member.display_name} (${member.email}) the owner of family ${familyId}`,
        (receipt) => api.assignFamilyOwner(familyId, member.membership_id, receipt),
      );
      if (done === undefined) return; // cancelled: nothing was sent
      toast(`${member.display_name} is now the owner`);
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? (e.detailMessage ?? e.message) : "Update failed", "error");
      reload();
    } finally {
      setBusy(false);
    }
  }

  if (error) {
    return (
      <p role="alert" className="mb-4 text-sm text-destructive">
        Couldn't check for families without an owner. {error}
      </p>
    );
  }
  if (!data || (!data.length && offset === 0)) return null;
  return (
    <Card className="mb-4 space-y-4 text-sm">
      <div>
        <h2 className="text-base font-semibold">Families without an owner</h2>
        <p className="text-muted-foreground">
          Nobody in these families can manage them. Make one of their members the owner. You get no
          access to their records. The change is recorded in the audit log, the new owner has to
          sign in again, and the family is told by email if this server sends email.
        </p>
        <p className="mt-2">
          First ask the new owner to open the app on their phone while it is online. Signing them
          out deletes entries their phone has not sent yet.
        </p>
      </div>
      {data.map((family) => (
        <section key={family.family_id} aria-label={`Family ${family.family_id}`}>
          <h3 className="break-all font-medium">Family {family.family_id}</h3>
          <ul className="divide-y divide-border">
            {family.members.map((m) => (
              <li key={m.membership_id} className="flex flex-wrap items-center gap-3 py-2">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium">{m.display_name}</span>
                    <Badge>{m.role}</Badge>
                  </div>
                  <div className="truncate text-muted-foreground">{m.email}</div>
                  {m.blocker && <p>{BLOCKERS[m.blocker]}</p>}
                </div>
                {!m.blocker && (
                  <Button
                    variant="outline"
                    disabled={busy}
                    aria-label={`Make ${m.display_name} the owner`}
                    onClick={() => void assign(family.family_id, m)}
                  >
                    Make owner
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {(offset > 0 || data.length === PAGE) && (
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            disabled={busy || loading || offset === 0}
            onClick={() => setOffset(offset - PAGE)}
          >
            Previous families
          </Button>
          <Button
            variant="outline"
            disabled={busy || loading || data.length < PAGE}
            onClick={() => setOffset(offset + PAGE)}
          >
            Next families
          </Button>
        </div>
      )}
    </Card>
  );
}
