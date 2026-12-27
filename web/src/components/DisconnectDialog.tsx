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
import { keptNamesNote, linksNotKeptMessage } from "@/lib/disconnect";
import { useOffline } from "@/lib/offlineState";
import { refreshRealtimeResources } from "@/lib/realtime";
import { cn } from "@/lib/utils";
import { outcomeUnknown, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Connection } from "@/lib/types";

type Mode = "preserve" | "remove";

/** The server's 409 for a connection that left the status it was asked about. Its other 409s
 *  (a busy lock, the person limit) keep the dialog as it is. */
const isConnectionChanged = (err: ApiError) =>
  err.status === 409 && (err.detail as { code?: unknown } | undefined)?.code === "connection_changed";

/**
 * Disconnect from another unit — the ONE disconnect UI (Connections page and the Sharing
 * overview). Two independent choices: PRESERVE (copy their people into your tree as managed
 * members so the family history survives) or REMOVE (sever cleanly; the connected people
 * disappear from your tree), and whether to also revoke the records YOUR unit shared with them.
 * Records they shared with you are never touched, and emergency access always ends.
 *
 * A request that was never accepted has nothing to keep or take back — identity links, record
 * shares and emergency grants all need an accepted connection — so it gets a plain confirm with
 * no choices: cancel one this family sent, decline one it received.
 *
 * Mount it to open it. What it asks is fixed by the connection as it was then. If the status
 * changes while it is open, or the server says it already had, it says so and offers nothing
 * else, so a confirm never applies to a connection the person didn't see.
 */
export function DisconnectDialog({
  connection: c,
  familyId,
  stale = false,
  onClose,
}: {
  connection: Pick<Connection, "id" | "other_family_name" | "status" | "direction">;
  familyId: string;
  /** `connection` is only a cached copy right now, so a request can't be ended from it. */
  stale?: boolean;
  onClose: () => void;
}) {
  const [opened] = useState(c);
  const pending = opened.status === "pending";
  const declining = pending && opened.direction === "incoming";
  const offline = useOffline();
  const qc = useQueryClient();
  const choiceId = useId();
  const [mode, setMode] = useState<Mode>("preserve");
  const [revokeShares, setRevokeShares] = useState(false);
  const [refused, setRefused] = useState(false);
  // The same resources the server publishes for a disconnect, so this family's other views
  // (connected tree, family history, shares overview, every break-glass view) drop what it
  // can no longer see — cancel-then-invalidate, so a response fetched before the revoke
  // can't land afterwards as fresh. "members" has no fan-out and refreshes just its own key.
  const refreshAccess = () =>
    refreshRealtimeResources(qc, familyId, [
      "connections",
      "links",
      "tree",
      "members",
      "relationships",
      "shares",
      "break-glass",
    ]);

  const disconnect = useMutation({
    mutationFn: async () => {
      if (declining) {
        await api.rejectConnection(c.id);
        return 0;
      }
      const ended = await (pending
        ? api.revokeConnection(familyId, c.id, "pending")
        : api.revokeConnection(familyId, c.id, "accepted", mode, revokeShares));
      return ended.relationships_not_kept;
    },
    onSuccess: async (notKept) => {
      const lost = linksNotKeptMessage(notKept);
      const title = declining
        ? "Request declined"
        : pending
          ? "Request cancelled"
          : mode === "preserve"
            ? `Disconnected — ${c.other_family_name}'s people kept in your tree`
            : "Disconnected";
      if (lost) toast.warning(title, { description: lost, duration: 15_000 });
      else toast.success(title);
      onClose();
      await refreshAccess();
    },
    onError: (err) => {
      // Twins: Android SharingProtectedContent ↔ iOS SharingAccessContent.connectionFailure.
      // A lost answer can hide a committed revoke. Retire its confirmation, refresh all
      // affected access and require a new explicit action; never replay the write.
      // Cleanup also runs offline; invalidated access queries resume on reconnect.
      if (outcomeUnknown(err)) {
        toast.error(UNCONFIRMED_WRITE_MESSAGE);
        onClose();
        void refreshAccess();
        return;
      }
      if (err instanceof ApiError && isConnectionChanged(err)) {
        setRefused(true);
        return;
      }
      toast.error(
        err instanceof ApiError
          ? err.message
          : declining
            ? "Could not decline the request."
            : pending
              ? "Could not cancel the request."
              : "Could not disconnect.",
      );
    },
  });

  // Our own write changes the status before its answer arrives; that isn't someone else's change.
  const ownWrite = disconnect.isPending || disconnect.isSuccess;
  const changed =
    refused ||
    (opened.status !== "pending" && opened.status !== "accepted") ||
    (!ownWrite && c.status !== opened.status);
  // Re-read what the person is sent back to: a row that already ended would only bring them here
  // again.
  useEffect(() => {
    if (changed) void refreshAccess();
  }, [changed]);
  const onOpenChange = (open: boolean) => {
    if (!open) onClose();
  };

  if (changed) {
    return (
      <Dialog open onOpenChange={onOpenChange}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>This connection changed</DialogTitle>
            <DialogDescription>
              Your connection with {c.other_family_name} isn't in the state it was when you opened
              this, so nothing was sent or ended from here. Close this and review it again.
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 flex justify-end">
            <Button onClick={onClose}>Close</Button>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  if (pending) {
    return (
      <ConfirmDialog
        open
        onOpenChange={onOpenChange}
        title={declining ? "Decline this connection request?" : "Cancel this connection request?"}
        description={
          declining
            ? `${c.other_family_name} will see that you declined. Declining doesn't change your tree or your records.`
            : `You and ${c.other_family_name} haven't connected yet, so there's nothing to keep or remove. Cancelling the request doesn't change your tree or your records.`
        }
        confirmLabel={declining ? "Decline" : "Cancel request"}
        cancelLabel="Keep request"
        loading={disconnect.isPending}
        confirmDisabled={offline || stale}
        onConfirm={() => disconnect.mutate()}
      >
        {!disconnect.isPending && (offline || stale) && (
          <p role="status" className="mt-3 text-xs text-muted-foreground">
            We can't check right now whether this request is still open. Try again when you're
            connected.
          </p>
        )}
      </ConfirmDialog>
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
    <Dialog open onOpenChange={onOpenChange}>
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
              body={`Copy ${c.other_family_name}'s relatives into your tree as managed people (names, demographics, and how they're related), so your family history survives. ${keptNamesNote(c.other_family_name)}`}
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
          <Button variant="outline" onClick={onClose} disabled={disconnect.isPending}>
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
