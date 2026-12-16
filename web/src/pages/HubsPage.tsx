import { HeartPulse, Plus } from "lucide-react";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { HubList } from "@/components/hubs/HubList";
import { NewHubDialog } from "@/components/hubs/NewHubDialog";
import { PageHeader } from "@/components/PageHeader";
import { PageSetup } from "@/components/PageSetup";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { LoadingScreen } from "@/components/ui/feedback";
import { useOffline } from "@/lib/offlineState";
import { useFeatureFlags } from "@/lib/featureFlags";
import { HubCopy } from "@/lib/hubs";
import { useHubCapability, useHubTemplates, useMemberHubs } from "@/lib/useHubs";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Hubs for the header-selected person: their hubs (condition templates + their own),
 * "New hub" / "Start from a template" behind `hub_builder`, and — as before hubs — the built-in
 * dashboards they don't have yet, each one tap from adding the condition that switches it on.
 * TWIN: Android `ui/HubsScreen.kt`, iOS `HubsScreen`.
 */
export function HubsPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const { activeMemberId, members } = useActiveMember();
  const { canEdit, canBuild } = useHubCapability();
  const flag = useFeatureFlags();
  const showBuilder = canEdit && flag("hub_builder");
  const offline = useOffline();
  const templates = useHubTemplates(familyId);
  const hubs = useMemberHubs(familyId, activeMemberId);
  const member = members.find((m) => m.id === activeMemberId) ?? null;
  if (!activeUnit) return <LoadingScreen />;
  // a person "has" a template when any of their hubs (hidden ones too — a dismissed template
  // was a choice) carries its `template_key`. Only a successful list decides — a failed read
  // must not offer every template again.
  const have = new Set((hubs.data ?? []).map((h) => h.template_key).filter(Boolean));
  const more = hubs.isSuccess ? (templates.data ?? []).filter((t) => !have.has(t.key)) : [];
  const heading = "mb-2 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground";

  return (
    <div>
      {/* the one-time first-run prompt for a builder with no hubs yet (key "hubs"). */}
      {showBuilder && (
        <PageSetup
          pageKey="hubs"
          icon={<HeartPulse />}
          title={HubCopy.firstHubTitle}
          description={HubCopy.firstHubBody}
          empty={hubs.isSuccess && (hubs.data ?? []).length === 0}
          action={
            <NewHubDialog
              familyId={familyId}
              memberId={activeMemberId}
              mode="blank"
              trigger={
                <Button disabled={offline} title={offline ? HubCopy.offline : undefined}>
                  <Plus /> {HubCopy.newHub}
                </Button>
              }
            />
          }
        />
      )}
      <PageHeader
        title="Condition hubs"
        description={canBuild ? HubCopy.indexBuild : HubCopy.indexRead}
        actions={
          showBuilder ? (
            <WriteGate>
              <NewHubDialog
                familyId={familyId}
                memberId={activeMemberId}
                mode="blank"
                trigger={
                  <Button disabled={offline} title={offline ? HubCopy.offline : undefined}>
                    <Plus /> {HubCopy.newHub}
                  </Button>
                }
              />
              <NewHubDialog
                familyId={familyId}
                memberId={activeMemberId}
                mode="template"
                trigger={<Button variant="outline" disabled={offline} title={offline ? HubCopy.offline : undefined}>{HubCopy.startFromTemplate}</Button>}
              />
            </WriteGate>
          ) : undefined
        }
      />
      {offline && canBuild && <p className="mb-3 text-sm text-muted-foreground">{HubCopy.offline}</p>}
      <section className="mb-8">
        <h2 className={heading}>Your hubs</h2>
        <HubList familyId={familyId} memberId={activeMemberId} memberName={member?.display_name ?? "this person"} />
      </section>
      {more.length > 0 && member && (
        <section>
          <h2 className={heading}>More dashboards</h2>
          <p className="mb-3 text-sm text-muted-foreground">
            {canEdit ? HubCopy.moreEdit.replace("{person}", member.display_name) : HubCopy.moreRead}
          </p>
          <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))]">
            {more.map((t) => (
              <div key={t.key} className="flex flex-col rounded-xl border border-dashed bg-muted/20 p-4">
                <div className="flex items-center gap-2">
                  <span className="flex size-8 items-center justify-center rounded-lg bg-muted text-muted-foreground">
                    <HeartPulse className="size-4" aria-hidden />
                  </span>
                  <span className="font-medium text-muted-foreground">{t.label}</span>
                </div>
                <div className="mt-3 flex-1" />
                <WriteGate fallback={<p className="text-xs font-medium text-muted-foreground">Not currently tracked</p>}>
                  <AddRecordDialog
                    familyId={familyId}
                    member={member}
                    defaultType="condition"
                    allowedTypes={["condition"]}
                    defaultTitle={t.title}
                    trigger={
                      <Button variant="outline" size="sm" className="w-full">
                        <Plus /> {HubCopy.addCondition.replace("{person}", member.display_name)}
                      </Button>
                    }
                  />
                </WriteGate>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
