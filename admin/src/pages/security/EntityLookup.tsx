import { useState } from "react";
import { Drawer } from "@/components/Drawer";
import { Button } from "@/components/ui";
import type { SecopsEntityOut } from "@/lib/secopsTypes";
import { EntityLookupDialog } from "./EntityLookupDialog";
import { EntityPanel } from "./EntityPanel";

export function EntityLookup({ onChanged }: { onChanged?: () => void }) {
  const [asking, setAsking] = useState(false);
  const [entity, setEntity] = useState<SecopsEntityOut | null>(null);
  const [outOfDate, setOutOfDate] = useState(false);

  return (
    <>
      <Button variant="outline" onClick={() => setAsking(true)}>Look up account or network</Button>
      <EntityLookupDialog
        open={asking}
        onClose={() => setAsking(false)}
        onResult={(found) => {
          setAsking(false);
          setOutOfDate(false);
          setEntity(found);
        }}
      />
      <Drawer open={entity !== null} title={entity?.label ?? ""} width="lg" onClose={() => setEntity(null)}>
        {outOfDate && (
          <p className="mb-4 rounded-md border border-border bg-muted p-3 text-sm">
            This view is from before your last action. Look it up again to see the current state.
          </p>
        )}
        {entity && (
          <EntityPanel
            entity={entity}
            onChanged={() => {
              setOutOfDate(true);
              onChanged?.();
            }}
          />
        )}
      </Drawer>
    </>
  );
}
