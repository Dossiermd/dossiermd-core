import { useState } from "react";
import { Check, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DocumentForm } from "@/components/GettingStartedWizard";
import type { FollowUpProps } from "./followUps";

/** "Upload more documents": the wizard's own document form (same cap check, scan-state, key-retry
 *  and password-protected-file copy), looped. The form records each upload in the recap itself;
 *  after one lands it offers "Add another" or "Done". TWIN: Android / iOS OnboardDocumentForm. */
export function MoreDocumentsStep({ familyId, self, onDone }: FollowUpProps) {
  const [uploaded, setUploaded] = useState(0);
  const [adding, setAdding] = useState(true);
  if (adding) {
    return (
      <DocumentForm
        key={uploaded}
        familyId={familyId}
        self={self}
        onDone={() => { setUploaded((n) => n + 1); setAdding(false); }}
      />
    );
  }
  return (
    <div className="w-full space-y-3 text-left">
      <p role="status" className="text-sm text-muted-foreground">
        {uploaded === 1 ? "1 document uploaded." : `${uploaded} documents uploaded.`}
      </p>
      <Button variant="outline" className="w-full" onClick={() => setAdding(true)}>
        <Plus /> Add another
      </Button>
      <Button className="w-full" onClick={onDone}>
        <Check /> Done
      </Button>
    </div>
  );
}
