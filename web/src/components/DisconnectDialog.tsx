import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Switch } from "@/components/ui/switch";
import { api, ApiError } from "@/lib/api";
import { refreshRealtimeResources } from "@/lib/realtime";
import { cn } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Connection } from "@/lib/types";

type Mode = "preserve" | "remove";

/**
 * Disconnect from another unit — the ONE disconnect UI (Connections page and the Sharing
 * overview). Two independent choices: PRESERVE (copy their people into your tree as managed
 * members so the family history survives) or REMOVE (sever cleanly; the connected people
 * disappear from your tree), and whether to also revoke the records YOUR unit shared with them.
 * Records they shared with you are never touched, and emergency access always ends.
 *
 * A request that was never accepted (`status: "pending"`) has nothing to keep or take back —
 * identity links, record shares and emergency grants all need an accepted connection — so it
 * gets a plain "cancel the request" confirm that sends remove, with no choices. So does any other
 * known status that isn't accepted: a request the other family declines while this is open comes
 * back "rejected" on the refresh and must not turn into the keep/remove choice. An accepted
 * connection and an unknown status (not passed) get the full choice, so a plain remove never
 * reaches an accepted connection unchosen.
 */
export function DisconnectDialog({
  connection: c,
  familyId,
  open,
  onOpenChange,
}: {
  connection: Pick<Connection, "id" | "other_family_name"> & Partial<Pick<Connection, "status">>;
  familyId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const pending = c.status !== undefined && c.status !== "accepted";
  const qc = useQueryClient();
  const choiceId = useId();
  const [mode, setMode] = useState<Mode>("preserve");
  const [revokeShares, setRevokeShares] = useState(false);
  // Each opening starts from the safe defaults: the Connections page keeps this dialog mounted
  // between openings, and a permanent revoke the user backed out of must not come back pre-set.
  useEffect(() => {
    if (open) {
      setMode("preserve");
      setRevokeShares(false);
    }
  }, [open]);

  const disconnect = useMutation({
    mutationFn: () =>
      pending
        ? api.revokeConnection(c.id, "remove", false)
        : api.revokeConnection(c.id, mode, revokeShares),
    onSuccess: async () => {
      toast.success(
        pending
          ? "Request cancelled"
          : mode === "preserve"
            ? `Disconnected — ${c.other_family_name}'s people kept in your tree`
            : "Disconnected",
      );
      // Close before the refresh lands: the Connections page renders this dialog only for an
      // accepted connection, so the refreshed list would otherwise unmount it while open.
      onOpenChange(false);
      // The same resources the server publishes for a disconnect, so this family's other views
      // (connected tree, family history, shares overview, every break-glass view) drop what it
      // can no longer see — cancel-then-invalidate, so a response fetched before the revoke
      // can't land afterwards as fresh. "members" has no fan-out and refreshes just its own key.
      await refreshRealtimeResources(qc, familyId, [
        "connections",
        "links",
        "tree",
        "members",
        "shares",
        "break-glass",
      ]);
    },
    onError: (err) => {
      // Twins: Android SharingProtectedContent ↔ iOS SharingAccessContent.connectionFailure.
      // A lost answer can hide a committed revoke. Retire its confirmation, refresh all
      // affected access and require a new explicit action; never replay the write.
      // Cleanup also runs offline; invalidated access queries resume on reconnect.
      if (outcomeUnknown(err)) {
        toast.error(UNCONFIRMED_WRITE_MESSAGE);
        onOpenChange(false);
        void refreshRealtimeResources(qc, familyId, [
          "connections", "links", "tree", "members", "shares", "break-glass",
        ]);
        return;
      }
      // 409: the request was declined or withdrawn meanwhile, so there's nothing left to cancel.
      // Re-read the lists too: a row still showing "pending" would otherwise offer it again.
      if (pending && err instanceof ApiError && err.status === 409) {
        toast.error("This request has already ended, so there's nothing to cancel.");
        onOpenChange(false);
        void refreshRealtimeResources(qc, familyId, ["connections", "shares"]);
        return;
      }
      toast.error(
        err instanceof ApiError
          ? err.message
          : pending
            ? "Could not cancel the request."
            : "Could not disconnect.",
      );
    },
  });

  if (pending) {
    return (
      <ConfirmDialog
        open={open}
        onOpenChange={onOpenChange}
        title="Cancel this connection request?"
        description={`You and ${c.other_family_name} haven't connected yet, so there's nothing to keep or remove. Cancelling the request doesn't change your tree or your records.`}
        confirmLabel="Cancel request"
        cancelLabel="Keep request"
        loading={disconnect.isPending}
        onConfirm={() => disconnect.mutate()}
      />
    );
  }

  const Option = ({ value, title, body }: { value: Mode; title: string; body: string }) => (
    <button
      type="button"
      onClick={() => setMode(value)}
      aria-pressed={mode === value}
      className={cn(
        "w-full rounded-md border p-3 text-left transition-colors",
        mode === value ? "border-primary bg-primary/5 ring-1 ring-primary" : "hover:bg-accent",
      )}
    >
      <p className="text-sm font-medium">{title}</p>
      <p className="mt-0.5 text-xs text-muted-foreground">{body}</p>
    </button>
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Disconnect from {c.other_family_name}?</DialogTitle>
          <DialogDescription>
            You'll stop sharing a live family tree with {c.other_family_name}. Choose what happens
            to their people in your tree and to the records you've shared with them.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4 space-y-4">
          <div role="group" aria-labelledby={choiceId} className="space-y-2">
            <p id={choiceId} className="text-xs font-semibold">Their people in your tree</p>
            <Option
              value="preserve"
              title="Keep their people in my tree"
              body={`Copy ${c.other_family_name}'s relatives into your tree as managed people (names, demographics, and how they're related), so your family history survives.`}
            />
            <Option
              value="remove"
              title="Remove from my tree"
              body="Disconnect cleanly. Their people disappear from your tree; nothing is copied."
            />
          </div>
          {/* Independent of the tree choice above — shown and sent
              in both modes, and it only ever reaches records going OUT of this family. */}
          <div className="space-y-1.5">
            <p className="text-xs font-semibold">Records you shared with {c.other_family_name}</p>
            <label className="flex items-center justify-between gap-3 rounded-md border bg-muted px-3 py-2 text-xs text-muted-foreground">
              <span>Also revoke records you shared with {c.other_family_name}</span>
              <Switch checked={revokeShares} onCheckedChange={setRevokeShares} />
            </label>
            <p className="px-1 text-xs text-muted-foreground">
              Records {c.other_family_name} shared with you aren't affected — they stay until{" "}
              {c.other_family_name} revokes them.
            </p>
            {revokeShares && (
              <p className="px-1 text-xs text-destructive">
                This is permanent: {c.other_family_name} loses access to every record you shared
                with them, and it can't be restored even if you reconnect. Leave this off to let
                them keep what you already shared.
              </p>
            )}
          </div>
          <div className="space-y-1.5">
            <p className="text-xs font-semibold">Emergency access</p>
            <p className="flex gap-2 px-1 text-xs text-muted-foreground">
              <ShieldAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
              <span>
                If you've set up emergency access with {c.other_family_name}, it ends in both
                directions: grants are switched off, pending requests are cancelled, and emergency
                report links already released stop working.
              </span>
            </p>
          </div>
        </div>
        {/* Reconnecting is a fresh start — surface it so the "we reconnected but the tree is
            empty" surprise doesn't happen silently. */}
        <p className="mt-3 text-xs text-muted-foreground">
          Reconnecting later starts a new connection: you'll re-link people, and records logged
          while disconnected aren't shared retroactively.
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={disconnect.isPending}>
            Cancel
          </Button>
          <Button
            variant={mode === "remove" || revokeShares ? "destructive" : "default"}
            onClick={() => disconnect.mutate()}
            disabled={disconnect.isPending}
          >
            {disconnect.isPending && <Spinner className="size-4" />}
            {mode === "preserve" ? "Keep & disconnect" : "Disconnect"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
