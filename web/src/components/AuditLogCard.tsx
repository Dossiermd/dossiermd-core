import { useQuery } from "@tanstack/react-query";
import { ScrollText } from "lucide-react";
import { Link } from "react-router-dom";
import { AuditLogList } from "@/components/AuditLogList";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { useUnit } from "@/providers/UnitProvider";

const RECENT = 20;

/** Compact recent-activity glance for Settings. The full, filterable log lives on the
 *  dedicated Activity log page (`/audit`). */
export function AuditLogCard() {
  const { activeUnit } = useUnit();

  const log = useQuery({
    queryKey: ["audit", activeUnit?.id, RECENT],
    queryFn: () => api.auditLog(activeUnit!.id, { limit: RECENT }),
    enabled: !!activeUnit,
  });

  const entries = log.data ?? [];

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <ScrollText className="size-4 text-muted-foreground" /> Activity log
        </CardTitle>
        <CardDescription>
          Every action in this unit — by you, co-members, and background services — newest first.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {log.isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner className="size-5" />
          </div>
        ) : entries.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">No activity yet.</p>
        ) : (
          <>
            <AuditLogList entries={entries} />
            <div className="mt-3">
              <Link to="/audit" className="text-sm font-medium text-primary underline">
                View full activity log →
              </Link>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
