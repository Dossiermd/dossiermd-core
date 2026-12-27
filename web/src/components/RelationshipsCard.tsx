import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2, Users } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { PollReadError } from "@/components/PollReadError";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Spinner } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { alreadyDeleted, deleteFailure } from "@/lib/deleteFailure";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { readState, sectionReadError } from "@/lib/readState";
import { relationshipRefusal, sharedParentLinks } from "@/lib/relationships";
import type { Member, Relationship } from "@/lib/types";

// Person-centric relations map to the stored (from, to, type) edges.
type Relation = "parent" | "child" | "partner" | "sibling";
const RELATION_LABEL: Record<Relation, string> = {
  parent: "Parent",
  child: "Child",
  partner: "Partner",
  sibling: "Sibling",
};

export function RelationshipsCard({ familyId, member }: { familyId: string; member: Member }) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [reviewed, setReviewed] = useState(false);
  const [relation, setRelation] = useState<Relation>("parent");
  const [otherId, setOtherId] = useState("");
  const [shareParents, setShareParents] = useState(true);
  const [biological, setBiological] = useState(true);
  // The link awaiting confirmation, and which shared-parent links the user ticked to go too.
  const [pending, setPending] = useState<{
    rel: Relationship;
    otherId: string;
    label: string;
  } | null>(null);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());

  const rels = useQuery({
    queryKey: ["relationships", familyId],
    queryFn: () => api.listRelationships(familyId),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });

  const nameOf = (id: string) => members.data
    ? members.data.find((m) => m.id === id)?.display_name ?? "Unknown"
    : members.isError ? "Name unavailable" : "Loading name…";
  // Removing asks about named people and their shared parents, so both lists must have loaded.
  const canRemove = !!rels.data && !!members.data;

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["relationships", familyId] });
    qc.invalidateQueries({ queryKey: ["tree", familyId] });
    // A relationship edge also changes the cross-family merged tree and blood-relatives'
    // inherited-risk — refresh both so they don't lag (the add/remove paths reuse this helper).
    qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
    qc.invalidateQueries({ queryKey: ["hereditary-risk", familyId] });
  };

  const buildBody = (): Parameters<typeof api.createRelationship>[1] => {
    const body = relation === "parent"
      ? { from_member_id: otherId, to_member_id: member.id, relation_type: "parent" }
      : relation === "child"
        ? { from_member_id: member.id, to_member_id: otherId, relation_type: "parent" }
        : { from_member_id: member.id, to_member_id: otherId, relation_type: relation };
    return { ...body, link_shared_parents: shareParents,
      ...(relation === "sibling" ? { half: !shareParents } : {}),
      ...(relation === "partner" ? {} : { biological }) };
  };
  const add = useFormWrite<Parameters<typeof api.createRelationship>[1], Awaited<ReturnType<typeof api.createRelationship>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: member.id, endpoint: "relationships" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createRelationship(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    failureMessage: relationshipRefusal,
    onAcknowledged: () => {
      invalidate();
      toast.success("Relationship added");
      setOtherId("");
      setBiological(true);
    },
  });
  const reset = () => { setOtherId(""); setRelation("parent"); setShareParents(true); setBiological(true); setReviewed(false); };
  const ownerScope = [familyId, member.id, user?.id, epoch].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset();
  }, [ownerScope]);
  useEffect(() => {
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, reset);
  }, []);
  useEffect(() => {
    if (!add.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [add.snapshot]);

  const remove = useMutation({
    // The confirmed link first, then each ticked parent link, one at a time. A parent link
    // that fails doesn't stop the rest; the result says whether every one went. A link that is
    // already gone counts as removed: a second try after a lost answer must reach the parent links.
    mutationFn: async ({ id, parentLinkIds }: { id: string; parentLinkIds: string[] }) => {
      const removeLink = (linkId: string) =>
        api.deleteRelationship(familyId, linkId).catch((error) => {
          if (!alreadyDeleted(error)) throw error;
        });
      await removeLink(id);
      let allRemoved = true;
      for (const linkId of parentLinkIds) {
        try {
          await removeLink(linkId);
        } catch {
          allRemoved = false;
        }
      }
      return allRemoved;
    },
    onSuccess: (allRemoved) => {
      setPending(null);
      if (allRemoved) toast.success("Relationship removed");
      else
        toast.error(
          "Removed the sibling link, but couldn't remove every parent link — the list shows what's still recorded.",
        );
    },
    // Some links may be gone even on a failure — refresh so the list shows what's recorded.
    onSettled: invalidate,
  });

  // This person's relationships, described from their point of view. "No relationships yet."
  // only from a read that landed — `?? []` said it over a failed or pending read too.
  const read = readState(rels, (rows) =>
    rows.flatMap((r) => {
      const d = describe(r, member.id);
      return d ? [{ rel: r, label: d.label, otherId: d.otherId, otherName: nameOf(d.otherId) }] : [];
    }),
  );
  const subject = "this person's relationships";
  const people = "the people in this family";

  // Removing a sibling edge alone leaves the pair siblings (and blood relatives for family
  // history) while they share a recorded parent — list those links so the user can fix them too.
  const sharedLinks =
    pending?.rel.relation_type === "sibling"
      ? sharedParentLinks(rels.data ?? [], member.id, pending.otherId)
      : [];
  const sharedParentNames = [...new Set(sharedLinks.map((l) => l.from_member_id))]
    .map(nameOf)
    .join(" and ");

  const others = (members.data ?? []).filter((m) => m.id !== member.id);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Users className="size-4 text-muted-foreground" /> Relationships
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {rels.isError && read.state === "known" && (
          <PollReadError message={sectionReadError(subject)} stale subject={subject}
            onRetry={() => void rels.refetch()} checking={rels.isFetching} />
        )}
        {members.isError && (
          <PollReadError message={sectionReadError(people)} stale={members.data !== undefined} subject={people}
            onRetry={() => void members.refetch()} checking={members.isFetching} />
        )}
        {read.state === "pending" ? (
          <p className="text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void rels.refetch()}
            checking={false}
          />
        ) : rels.isError && read.value.length === 0 ? (
          null
        ) : read.value.length > 0 ? (
          <div className="space-y-1.5">
            {read.value.map((r) => (
              <div
                key={r.rel.id}
                className="flex items-center justify-between gap-3 rounded-md border bg-card px-3 py-2"
              >
                <p className="text-sm">
                  <span className="text-muted-foreground">{r.label}:</span>{" "}
                  <span className="font-medium">{r.otherName}</span>
                </p>
                <WriteGate>
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove ${r.label} relationship`}
                    disabled={!canRemove}
                    onClick={() => {
                      setTicked(new Set());
                      setPending({ rel: r.rel, otherId: r.otherId, label: r.label.toLowerCase() });
                    }}
                  >
                    <Trash2 />
                  </Button>
                </WriteGate>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No relationships yet.</p>
        )}

        <WriteGate>
          {!members.data ? null : others.length > 0 ? (
            <form
              aria-describedby={add.error ? "person-relationship-write-error" : undefined}
              className="border-t pt-3"
              onSubmit={(e) => {
                e.preventDefault();
                if (!otherId || add.editsLocked) return;
                const body = buildBody();
                add.correct(body);
                void add.submit(body);
              }}
            >
              <fieldset disabled={add.editsLocked} className="flex min-w-0 flex-wrap items-end gap-2">
              <Select
                className="w-32"
                value={relation}
                onChange={(e) => setRelation(e.target.value as Relation)}
                aria-label="Relation"
              >
                {(Object.keys(RELATION_LABEL) as Relation[]).map((r) => (
                  <option key={r} value={r}>
                    {RELATION_LABEL[r]}
                  </option>
                ))}
              </Select>
              <Select
                className="min-w-0 flex-1 basis-40"
                value={otherId}
                onChange={(e) => setOtherId(e.target.value)}
                aria-label="Person"
              >
                <option value="">Select person…</option>
                {others.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name}
                  </option>
                ))}
              </Select>
              <Button type="submit" size="sm" disabled={!otherId || add.editsLocked}>
                {add.busy && <Spinner className="size-4 text-primary-foreground" />}
                Add
              </Button>
              {relation !== "partner" && (
                <label className="flex w-full items-center justify-between gap-3 rounded-md border bg-muted px-3 py-2 text-xs text-muted-foreground">
                  <span className="min-w-0 break-words">
                    {relation === "sibling"
                      ? "Share parents (full sibling) — off for half-siblings"
                      : "Keep siblings consistent — share this parent with them"}
                  </span>
                  <Switch checked={shareParents} onCheckedChange={setShareParents} />
                </label>
              )}
              {relation !== "partner" && (
                <label className="flex w-full items-center justify-between gap-3 rounded-md border bg-muted px-3 py-2 text-xs text-muted-foreground">
                  <span className="min-w-0 break-words">Biological relative — turn off for an adoptive/step relation</span>
                  <Switch checked={biological} onCheckedChange={setBiological} />
                </label>
              )}
              </fieldset>
              <FormWriteError id="person-relationship-write-error" write={add} onRetry={add.retry} />
              {add.snapshot && !add.canRetry && !add.busy && <>
                <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
                {reviewed && <>
                  <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
                  <Button type="button" onClick={() => { add.startNewAfterReview(); reset(); }}>Start a new entry</Button>
                </>}
              </>}
            </form>
          ) : (
            <p className="border-t pt-3 text-xs text-muted-foreground">
              Add another person to this family to link relationships.
            </p>
          )}
        </WriteGate>

        <ConfirmDialog
          open={pending !== null}
          onOpenChange={(open) => {
            // Stay open while the removal runs: its onSuccess clears `pending`, which would
            // otherwise dismiss a second removal opened before the first finished.
            if (!open && !remove.isPending) { setPending(null); remove.reset(); }
          }}
          error={deleteFailure(remove.error, "Could not remove the relationship. Try again.")}
          destructive
          title={`Remove ${pending?.label ?? ""} link?`}
          description={
            pending
              ? `${nameOf(pending.otherId)} will no longer be recorded as ${member.display_name}'s ${pending.label}.`
              : undefined
          }
          confirmLabel="Remove"
          loading={remove.isPending}
          confirmDisabled={!canRemove}
          onConfirm={() => {
            if (!pending) return;
            remove.mutate({
              id: pending.rel.id,
              parentLinkIds: sharedLinks.filter((l) => ticked.has(l.id)).map((l) => l.id),
            });
          }}
        >
          {sharedLinks.length > 0 && (
            <div className="space-y-2 text-sm">
              <p className="text-muted-foreground">
                They'll still be shown as siblings, and as blood relatives for family history,
                because both are recorded as children of {sharedParentNames}. If one of these
                parent links is also wrong, tick it to remove it too:
              </p>
              <div className="space-y-1.5">
                {sharedLinks.map((l) => (
                  <label
                    key={l.id}
                    className="flex items-start gap-2 rounded-md border bg-card px-3 py-2"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={ticked.has(l.id)}
                      disabled={remove.isPending || !canRemove}
                      onChange={(e) => {
                        const next = new Set(ticked);
                        if (e.target.checked) next.add(l.id);
                        else next.delete(l.id);
                        setTicked(next);
                      }}
                    />
                    <span>
                      {nameOf(l.from_member_id)} — parent of {nameOf(l.to_member_id)}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          )}
        </ConfirmDialog>
      </CardContent>
    </Card>
  );
}

function describe(r: Relationship, meId: string): { label: string; otherId: string } | null {
  if (r.from_member_id !== meId && r.to_member_id !== meId) return null;
  // A non-biological parent/sibling edge is an adoptive/step/social link.
  const adopted = r.biological === false;
  if (r.relation_type === "parent") {
    if (r.from_member_id === meId)
      return { label: adopted ? "Adopted child" : "Child", otherId: r.to_member_id };
    return { label: adopted ? "Adopted parent" : "Parent", otherId: r.from_member_id };
  }
  const other = r.from_member_id === meId ? r.to_member_id : r.from_member_id;
  const siblingLabel = adopted ? "Adopted sibling" : r.half ? "Half-sibling" : "Sibling";
  return {
    label: r.relation_type === "partner" ? "Partner" : siblingLabel,
    otherId: other,
  };
}
