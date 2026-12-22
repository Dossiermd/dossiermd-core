import { useQueryClient } from "@tanstack/react-query";
import { GitFork } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Spinner } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { relationshipRefusal } from "@/lib/relationships";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useAuth } from "@/providers/AuthProvider";
import type { Member, RelationType } from "@/lib/types";

export function AddRelationshipDialog({ familyId, members }: { familyId: string; members: Member[] }) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [type, setType] = useState<RelationType>("parent");
  const [shareParents, setShareParents] = useState(true);
  const [biological, setBiological] = useState(true); // off = adoptive/step relation
  const reset = () => { setFrom(""); setTo(""); setShareParents(true); setBiological(true); };
  const buildBody = (): Parameters<typeof api.createRelationship>[1] => (
        {
          from_member_id: from,
          to_member_id: to,
          relation_type: type,
          link_shared_parents: shareParents,
          ...(type === "sibling" ? { half: !shareParents } : {}),
          // Parent/sibling edges can be adoptive/step; partner is non-genetic already.
          ...(type === "partner" ? {} : { biological }),
        }
  );
  const write = useFormWrite<Parameters<typeof api.createRelationship>[1], Awaited<ReturnType<typeof api.createRelationship>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "relationships" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createRelationship(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    failureMessage: relationshipRefusal,
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["relationships", familyId] });
      toast.success("Relationship added");
      setOpen(false);
      setFrom("");
      setTo("");
      setShareParents(true);
      setBiological(true);
    },
  });
  const scope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope;
    reset();
    setConfirmLeave(false);
    setReviewed(false);
    // Session/subject teardown clears editor fields as well as the canonical attempt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [familyId, user?.id, epoch, ""]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); setReviewed(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);
  const requestOpen = (next: boolean) => {
    if (!next && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next) { write.clear(); reset(); setReviewed(false); }
  };

  const verb =
    type === "parent" ? "is the parent of" : type === "sibling" ? "is a sibling of" : "is the partner of";

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      <DialogTrigger asChild>
        <Button variant="outline">
          <GitFork /> Add relationship
        </Button>
      </DialogTrigger>
      <DialogContent>
        <form aria-describedby={write.error ? "relationship-write-error" : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (from === to) {
              toast.error("Pick two different people.");
              return;
            }
            if (write.editsLocked) return;
            const body = buildBody();
            write.correct(body);
            void write.submit(body);
          }}
        >
          <DialogHeader>
            <DialogTitle>Add a relationship</DialogTitle>
            <DialogDescription>
              Connect two people so the family tree and hereditary insights work.
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <fieldset disabled={write.editsLocked} className="space-y-4">
            <Field label="Person" htmlFor="rel-from">
              <Select id="rel-from" required value={from} onChange={(e) => setFrom(e.target.value)}>
                <option value="">Select…</option>
                {members
                  .filter((m) => m.id !== to)
                  .map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                    </option>
                  ))}
              </Select>
            </Field>
            <Field label="Relationship" htmlFor="rel-type">
              <Select id="rel-type" value={type} onChange={(e) => setType(e.target.value as RelationType)}>
                <option value="parent">is the parent of</option>
                <option value="sibling">is a sibling of</option>
                <option value="partner">is the partner of</option>
              </Select>
            </Field>
            <Field label="Person" htmlFor="rel-to">
              <Select id="rel-to" required value={to} onChange={(e) => setTo(e.target.value)}>
                <option value="">Select…</option>
                {members
                  .filter((m) => m.id !== from)
                  .map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                    </option>
                  ))}
              </Select>
            </Field>
            <p className="text-xs text-muted-foreground">
              Reads as: <span className="font-medium text-foreground">A</span> {verb}{" "}
              <span className="font-medium text-foreground">B</span>.
            </p>
            {(type === "sibling" || type === "parent") && (
              <div className="rounded-md border bg-muted p-3">
                <div className="flex items-center justify-between gap-3">
                  <label htmlFor="rel-share" className="text-sm font-medium">
                    {type === "sibling"
                      ? "Link both to each other’s parents"
                      : "Also link the child’s siblings"}
                  </label>
                  <Switch id="rel-share" checked={shareParents} onCheckedChange={setShareParents} />
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  Full siblings share parents. Turn off for half- or step-siblings.
                </p>
              </div>
            )}
            {type !== "partner" && (
              <div className="rounded-md border bg-muted p-3">
                <div className="flex items-center justify-between gap-3">
                  <label htmlFor="rel-biological" className="text-sm font-medium">
                    Biological relative
                  </label>
                  <Switch
                    id="rel-biological"
                    checked={biological}
                    onCheckedChange={setBiological}
                  />
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  Turn off for an adoptive, step, or social relation — it shows in the tree but is
                  excluded from hereditary insights.
                </p>
              </div>
            )}
            </fieldset>
            <FormWriteError id="relationship-write-error" write={write} onRetry={write.retry} />
            {write.snapshot && !write.canRetry && !write.busy && <>
              <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
              {reviewed && <>
                <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
                <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); setReviewed(false); }}>Start a new entry</Button>
              </>}
            </>}
            <Button type="submit" className="w-full" disabled={write.editsLocked}>
              {write.busy && <Spinner className="size-4 text-primary-foreground" />}
              Add relationship
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      confirmLabel="Leave" cancelLabel="Keep editing"
      onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
