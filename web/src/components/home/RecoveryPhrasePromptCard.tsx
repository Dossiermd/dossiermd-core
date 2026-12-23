import { KeyRound } from "lucide-react";
import { Link } from "react-router-dom";
import { buttonVariants } from "@/components/ui/button";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

// ↔ Android ui/RecoveryPhrasePromptCard.kt / iOS Screens/RecoveryPhrasePromptCard.swift.
export const RECOVERY_PROMPT_TITLE = "Make a new recovery phrase";
export const RECOVERY_PROMPT_BODY = "This family has no recovery phrase you can use. If you forget your password and have no other signed-in device, you could lose its records.";
export const RECOVERY_PROMPT_ACTION = "Make a phrase";

/** For an owner of a family whose phrase nobody holds: after another owner deleted the shared
 *  family, after leaving one, or once the owner who held it is gone. No "Not now": the server
 *  drops the family from the list as soon as an owner makes a phrase. */
export function RecoveryPhrasePromptCard() {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  if (!activeUnit || !user?.recovery_phrase_needed?.includes(activeUnit.id)) return null;
  return (
    <section aria-labelledby="recovery-prompt-title" className="flex flex-wrap items-center gap-4 rounded-[22px] border border-border bg-card p-4 sm:p-5">
      <KeyRound className="size-6 shrink-0 text-primary" aria-hidden="true" />
      <div className="min-w-0 flex-1 basis-60">
        <h2 id="recovery-prompt-title" className="font-serif text-[18px] font-semibold">{RECOVERY_PROMPT_TITLE}</h2>
        <p className="text-sm text-muted-foreground">{RECOVERY_PROMPT_BODY}</p>
      </div>
      <Link to="/security" className={buttonVariants({ size: "sm" })}>{RECOVERY_PROMPT_ACTION}</Link>
    </section>
  );
}
