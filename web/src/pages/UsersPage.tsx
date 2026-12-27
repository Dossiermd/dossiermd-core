import { ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import { FamilyAccessInventory } from "@/components/FamilyAccessInventory";
import { InviteUserDialog } from "@/components/InviteUserDialog";
import { PageHeader } from "@/components/PageHeader";
import { HelpLink } from "@/help/components";
import { LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { ACCESS_KINDS } from "@/lib/doctorSharing";
import { useUnitRole } from "@/lib/roles";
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
        <p className="text-[12.5px] font-medium leading-relaxed text-muted-foreground">
          <strong className="font-semibold text-foreground">Owner</strong> has full control, including ownership and family settings.{" "}
          <strong className="font-semibold text-foreground">Admin</strong> manages users, settings, and all records.{" "}
          <strong className="font-semibold text-foreground">Can edit</strong> adds and changes records for any family member.{" "}
          <strong className="font-semibold text-foreground">View only</strong> can read but not change.
        </p>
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
