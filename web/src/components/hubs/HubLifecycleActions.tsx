import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { api, ApiError } from "@/lib/api";
import { HubCopy } from "@/lib/hubs";
import type { Hub } from "@/lib/hubTypes";
import { useInvalidateHubs } from "@/lib/useHubs";

type Action = "hide" | "revert" | "delete";

/** Hide a template hub, revert a customised one to its template, or delete a free-standing one
 *  (deleting a customised template row reverts it to the virtual hub). */
export function HubLifecycleActions({ familyId, hub }: { familyId: string; hub: Hub }) {
  const navigate = useNavigate();
  const invalidate = useInvalidateHubs();
  const [confirm, setConfirm] = useState<Action | null>(null);
  const templateHub = hub.is_virtual || hub.template_key != null;
  const canRevert = !hub.is_virtual && hub.customized && hub.template_restorable;
  const canDelete = !hub.is_virtual && !hub.template_restorable;
  const run = useMutation({
    mutationFn: async (what: Action) => {
      if (what === "hide") await api.setHubHidden(familyId, hub.id, true);
      else await api.deleteHub(familyId, hub.id, what === "revert");
    },
    onSuccess: (_r, what) => {
      invalidate(familyId);
      setConfirm(null);
      if (what === "revert" && hub.record_id) navigate(`/condition/${hub.record_id}`, { replace: true });
      else navigate("/hubs", { replace: true });
    },
    onError: (error, what) => {
      if (what === "revert" && error instanceof ApiError && error.status === 409) {
        toast.error(error.message);
        setConfirm(null);
        invalidate(familyId);
      } else toast.error("Couldn't update this hub.");
    },
  });
  const copy: Record<Action, { title: string; description: string; label: string }> = {
    hide: {
      title: `${HubCopy.hideHub}?`,
      description: "It leaves your hub list. Bring it back from “Show hidden hubs”.",
      label: HubCopy.hideHub,
    },
    revert: {
      title: `${HubCopy.revertToTemplate}?`,
      description: "Your changes to this hub are removed and the built-in layout comes back.",
      label: HubCopy.revertToTemplate,
    },
    delete: {
      title: "Delete this hub?",
      description: "The hub and its layout are removed. Your health data is not touched.",
      label: HubCopy.deleteHub,
    },
  };
  return (
    <div className="flex flex-wrap gap-2 border-t pt-4">
      {templateHub && (
        <Button type="button" variant="outline" size="sm" onClick={() => setConfirm("hide")}>
          {HubCopy.hideHub}
        </Button>
      )}
      {canRevert && (
        <Button type="button" variant="outline" size="sm" onClick={() => setConfirm("revert")}>
          {HubCopy.revertToTemplate}
        </Button>
      )}
      {canDelete && (
        <Button type="button" variant="outline" size="sm" className="text-destructive" onClick={() => setConfirm("delete")}>
          {HubCopy.deleteHub}
        </Button>
      )}
      {confirm && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setConfirm(null)}
          title={copy[confirm].title}
          description={copy[confirm].description}
          confirmLabel={copy[confirm].label}
          destructive={confirm !== "hide"}
          loading={run.isPending}
          onConfirm={() => run.mutate(confirm)}
        />
      )}
    </div>
  );
}
