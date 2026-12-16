import {
  Activity,
  FileText,
  FlagTriangleRight,
  HeartPulse,
  Link2,
  Share2,
  Shield,
  Stethoscope,
  Users,
} from "lucide-react";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/AdminShell";
import { SecurityNotices } from "@/components/SecurityNotices";
import { Card, EmptyState, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";

function Stat({ icon, label, value }: { icon: ReactNode; label: string; value: ReactNode }) {
  return (
    <Card className="flex items-center gap-4">
      <div className="flex size-11 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
        {icon}
      </div>
      <div className="min-w-0">
        <div className="truncate text-2xl font-bold">{value}</div>
        <div className="text-sm text-muted-foreground">{label}</div>
      </div>
    </Card>
  );
}

export function DashboardPage() {
  const { data: s, loading, error } = useLoad(() => api.stats());

  return (
    <>
      <PageHeader title="Dashboard" subtitle="Instance-wide overview." />
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load stats" hint={error} />}
      {s && (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Stat
            icon={<Users className="size-5" />}
            label="Patient accounts"
            value={`${s.active_users} / ${s.users}`}
          />
          <Stat icon={<Shield className="size-5" />} label="Operators" value={s.admins} />
          <Stat
            icon={<FlagTriangleRight className="size-5" />}
            label="Feature flags"
            value={s.feature_flags}
          />
          <Stat icon={<HeartPulse className="size-5" />} label="Tracked people" value={s.members} />
          <Stat
            icon={<Stethoscope className="size-5" />}
            label="Medical records"
            value={s.records}
          />
          <Stat icon={<FileText className="size-5" />} label="Documents" value={s.documents} />
          <Stat
            icon={<FileText className="size-5" />}
            label="Storage used"
            value={formatBytes(s.storage_bytes)}
          />
          <Stat icon={<Activity className="size-5" />} label="Measurements" value={s.measurements} />
          <Stat icon={<Activity className="size-5" />} label="Lab panels" value={s.lab_panels} />
          <Stat icon={<Link2 className="size-5" />} label="Connections" value={s.connections} />
          <Stat icon={<Share2 className="size-5" />} label="Active shares" value={s.shares} />
          <Stat
            icon={<Activity className="size-5" />}
            label="Audit events"
            value={s.audit_events}
          />
        </div>
      )}
      <SecurityNotices />
    </>
  );
}
