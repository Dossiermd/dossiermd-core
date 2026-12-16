import { Check } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmailInCard } from "@/components/settings/EmailInCard";
import { useUnitRole } from "@/lib/roles";
import { useAuth } from "@/providers/AuthProvider";
import type { FollowUpProps } from "./followUps";

/** "Set up your email-in address": the Settings card, inline, plus Done. The card renders nothing
 *  unless the person can edit (same gate here); its own switched-off state covers the flag. */
export function EmailInStep({ onDone }: FollowUpProps) {
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const available = !!user && canEdit;
  return (
    <div className="w-full space-y-3 text-left">
      {available ? (
        <EmailInCard showInboxLink={false} />
      ) : (
        <p className="text-sm text-muted-foreground">Email-in is not available on this account.</p>
      )}
      <Button className="w-full" onClick={onDone}>
        <Check /> Done
      </Button>
    </div>
  );
}
