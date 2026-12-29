import { ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import { FamilyAccessInventory } from "@/components/FamilyAccessInventory";
import { InviteUserDialog } from "@/components/InviteUserDialog";
import { PageHeader } from "@/components/PageHeader";
import { HelpLink } from "@/help/components";
import { LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { ACCESS_KINDS } from "@/lib/doctorSharing";
import { membershipAccessSummary, roleLabel, useUnitRole } from "@/lib/roles";
import { useUnit } from "@/providers/UnitProvider";

export function UsersPage() {
  const { activeUnit } = useUnit();
  const { canManage, isOwner } = useUnitRole();

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader
        title="Users & access"
        description={ACCESS_KINDS.find((k) => k.key === "logins")?.copy}
        actions={
          canManage ? (
            <InviteUserDialog familyId={activeUnit.id} canGrantOwner={isOwner} />
          ) : undefined
        }
      />

      <FamilyAccessInventory familyId={activeUnit.id} />

      <SectionCard label="Roles">
        <ul className="text-[12.5px] font-medium leading-relaxed text-muted-foreground">
          {(["owner", "admin", "member", "viewer"] as const).map((role) => (
            <li key={role}>
              <strong className="font-semibold text-foreground">{roleLabel(role)}</strong> · {membershipAccessSummary(role)}
            </li>
          ))}
        </ul>
        <div className="mt-3 text-[12.5px]">
          <Link to="/plan" className="mr-3 text-primary underline">Plan &amp; limits</Link>
          <HelpLink to="/help/members-and-seats">Learn more about members, logins &amp; invites</HelpLink>
        </div>
      </SectionCard>

      {!canManage && (
        <p className="mt-4 flex items-center gap-1.5 text-sm text-muted-foreground">
          <ShieldCheck className="size-4" /> Only owners and admins can invite users or change roles.
        </p>
      )}
    </div>
  );
}
