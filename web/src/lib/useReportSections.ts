import { useOptionalOperatorFlag } from "@/lib/featureFlags";
import { availableReportSections, REPORT_SECTION_KEYS } from "@/lib/report";
import type { ReportSection } from "@/lib/types";

/**
 * The report sections this unit's operator flags allow — the one input every report
 * picker (builder, share dialog, break-glass chips) offers and sends from. Twin: Android
 * `availableReportSections(session::operatorFlag)`, iOS `availableReportSections(session.operatorFlag)`.
 * Outside a FeatureFlagProvider (an isolated component mount) nothing is filtered.
 */
export function useAvailableReportSections(): ReportSection[] {
  const operatorFlag = useOptionalOperatorFlag();
  return operatorFlag ? availableReportSections(operatorFlag) : REPORT_SECTION_KEYS;
}
