import { PageHeader } from "@/components/PageHeader";
import { PlanSummaryCard } from "@/components/PlanSummaryCard";

export function PlanLimitsPage() {
  return <div><PageHeader title="Plan & limits" description="Your current plan, feature highlights and measured usage." /><PlanSummaryCard variant="full" /></div>;
}
