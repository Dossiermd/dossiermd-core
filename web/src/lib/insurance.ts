// Shared insurance helpers — labels + the deductible/out-of-pocket tracker math.
// Twin: Android ui/InsuranceScreen.kt (keep the categories, status set, and the YTD/
// deductible computation in sync). The financial totals are computed CLIENT-SIDE because
// amounts are Tier-1 (the server can't sum encrypted values).
import type { Schemas } from "@/lib/schema";

export type Policy = Schemas["InsurancePolicyOut"];
export type Claim = Schemas["InsuranceClaimOut"];
export type Expense = Schemas["MedicalExpenseOut"];

// --- claim status ------------------------------------------------------------
export const CLAIM_STATUSES = [
  "submitted",
  "in_review",
  "approved",
  "partially_approved",
  "denied",
  "appealed",
  "paid",
  "closed",
] as const;

export function claimStatusLabel(s: string): string {
  return (
    {
      submitted: "Submitted",
      in_review: "In review",
      approved: "Approved",
      partially_approved: "Partially approved",
      denied: "Denied",
      appealed: "Appealed",
      paid: "Paid",
      closed: "Closed",
    }[s] ?? s
  );
}

/** A UI tone bucket for the status pill: good / warn / bad / neutral. */
export function claimStatusTone(s: string): "good" | "warn" | "bad" | "neutral" {
  if (s === "paid" || s === "approved") return "good";
  if (s === "denied") return "bad";
  if (s === "partially_approved" || s === "appealed" || s === "in_review") return "warn";
  return "neutral";
}

// --- expense category --------------------------------------------------------
export const EXPENSE_CATEGORIES = [
  "copay",
  "coinsurance",
  "deductible",
  "prescription",
  "dental",
  "vision",
  "equipment",
  "therapy",
  "hospital",
  "lab",
  "premium",
  "other",
] as const;

export function expenseCategoryLabel(c: string): string {
  return (
    { coinsurance: "Coinsurance", copay: "Copay", other: "Other", lab: "Lab" }[c] ??
    c.charAt(0).toUpperCase() + c.slice(1)
  );
}

export const COVERAGE_TYPES = [
  "medical",
  "dental",
  "vision",
  "prescription",
  "travel",
  "life",
  "income",
  "other",
] as const;

export function coverageTypeLabel(c: string | null | undefined): string {
  if (!c) return "";
  return c.charAt(0).toUpperCase() + c.slice(1);
}

// --- money -------------------------------------------------------------------
/** Format an amount with its currency. A 3-letter ISO code uses Intl currency formatting;
 *  anything else (a symbol, blank) is prefixed as-is. */
export function formatMoney(amount: number | null | undefined, currency?: string | null): string {
  if (amount == null) return "—";
  const cur = (currency ?? "").trim();
  if (/^[A-Za-z]{3}$/.test(cur)) {
    try {
      return new Intl.NumberFormat(undefined, {
        style: "currency",
        currency: cur.toUpperCase(),
        maximumFractionDigits: 2,
      }).format(amount);
    } catch {
      /* fall through */
    }
  }
  const n = amount.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return cur ? `${cur}${n}` : n;
}

/** The dominant currency in a set of records (for the Overview header), else "". */
export function primaryCurrency(rows: { currency?: string | null }[]): string {
  const counts = new Map<string, number>();
  for (const r of rows) {
    const c = (r.currency ?? "").trim();
    if (c) counts.set(c, (counts.get(c) ?? 0) + 1);
  }
  let best = "";
  let n = 0;
  for (const [c, k] of counts) if (k > n) [best, n] = [c, k];
  return best;
}

// --- tracker math (client-side; Tier-1 amounts) ------------------------------
function inYear(iso: string, year: number): boolean {
  return iso.slice(0, 4) === String(year);
}

/** Total out-of-pocket expense amount for a year, optionally scoped to one policy. */
export function ytdOutOfPocket(expenses: Expense[], year: number, policyId?: string | null): number {
  return expenses
    .filter((e) => inYear(e.expense_date, year) && (policyId == null || e.policy_id === policyId))
    .reduce((s, e) => s + (e.amount || 0), 0);
}

/** Amount still owed back to the family: reimbursable expenses minus what's been reimbursed. */
export function reimbursableOwed(expenses: Expense[]): number {
  return expenses
    .filter((e) => e.reimbursable)
    .reduce((s, e) => s + Math.max(0, (e.amount || 0) - (e.reimbursed_amount || 0)), 0);
}

export interface PolicyProgress {
  ytd: number;
  deductiblePct: number | null; // null when no deductible set
  oopPct: number | null;
}

/** YTD spend attributed to a policy + progress toward its deductible / out-of-pocket max. */
export function policyProgress(policy: Policy, expenses: Expense[], year: number): PolicyProgress {
  const ytd = ytdOutOfPocket(expenses, year, policy.id);
  const clamp = (v: number) => Math.max(0, Math.min(1, v));
  return {
    ytd,
    deductiblePct: policy.deductible ? clamp(ytd / policy.deductible) : null,
    oopPct: policy.out_of_pocket_max ? clamp(ytd / policy.out_of_pocket_max) : null,
  };
}

export function countBy<T>(rows: T[], key: (r: T) => string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const r of rows) {
    const k = key(r);
    out[k] = (out[k] ?? 0) + 1;
  }
  return out;
}
