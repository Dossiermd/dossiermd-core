import { Link2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { Member } from "@/lib/types";

/** The person status-badge ladder (You / Linked·unit / Has login / Managed / Deceased),
 *  shared by the People list and the person header so they don't drift. */
export function MemberStatusBadges({ member, isMe }: { member: Member; isMe: boolean }) {
  return (
    <>
      {isMe ? (
        <Badge variant="success">You</Badge>
      ) : member.linked_unit_name ? (
        <Badge variant="secondary" title={`Linked to ${member.linked_unit_name}`}>
          <Link2 className="size-3" /> Linked · {member.linked_unit_name}
        </Badge>
      ) : member.user_id ? (
        <Badge variant="secondary">Has login</Badge>
      ) : (
        <Badge variant="outline">Managed</Badge>
      )}
      {member.is_deceased && <Badge variant="secondary">Deceased</Badge>}
    </>
  );
}
