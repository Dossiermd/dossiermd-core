import { FamilyKeyChangeCard } from "@/components/FamilyKeyChangeCard";
import { PageHeader } from "@/components/PageHeader";
import {
  DevicesCard,
  EmailCard,
  EncryptionKeysCard,
  PasskeysCard,
  PasswordCard,
  RecoveryPhraseCard,
  ResetHoldBanner,
  SecurityActivityCard,
  TwoFactorCard,
  ZeroKnowledgeCustodyCard,
} from "@/components/SecurityCards";

/**
 * Security — the one home for account protection: password, two-factor, passkeys and the
 * encryption-key explainer. Reachable from the top-right account menu (and from Settings).
 * The cards are shared components (components/SecurityCards.tsx), not duplicated here.
 */
export function SecurityPage() {
  return (
    <div className="mx-auto max-w-[1000px]">
      <PageHeader title="Security" />
      <ResetHoldBanner />
      <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]">
        <EmailCard />
        <PasswordCard />
        <TwoFactorCard />
        <PasskeysCard />
        <DevicesCard />
        <SecurityActivityCard />
        <RecoveryPhraseCard />
        <FamilyKeyChangeCard />
        <EncryptionKeysCard />
        <ZeroKnowledgeCustodyCard />
      </div>
    </div>
  );
}
