import { FamilyKeyChangeCard } from "@/components/FamilyKeyChangeCard";
import { PageHeader } from "@/components/PageHeader";
import {
  DevicesCard,
  EmailCard,
  EncryptionKeysCard,
  KeysReleasedNotice,
  PasskeysCard,
  PasswordCard,
  RecoveryPhraseCard,
  ResetHoldBanner,
  SecurityActivityCard,
  TwoFactorCard,
  ZeroKnowledgeCustodyCard,
} from "@/components/SecurityCards";
import { WriteGate } from "@/components/WriteGate";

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
      <KeysReleasedNotice />
      {/* Two fixed stacks, not rows: the cards differ too much in height to share a row, and a card
          never changes column when a form in it opens. */}
      <div className="grid items-start gap-4 md:grid-cols-2">
        <WriteGate anyRole block className="min-w-0">
          <div className="min-w-0 space-y-4">
            {/* First: Home's "Protect your health records" card leads here. */}
            <TwoFactorCard />
            <PasskeysCard />
            <EmailCard />
            <PasswordCard />
          </div>
        </WriteGate>
        <div className="min-w-0 space-y-4">
          <DevicesCard />
          <SecurityActivityCard />
          <RecoveryPhraseCard />
          <FamilyKeyChangeCard />
          <EncryptionKeysCard />
          <ZeroKnowledgeCustodyCard />
        </div>
      </div>
    </div>
  );
}
