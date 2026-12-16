import { describe, expect, it } from "vitest";
import {
  claimStatusLabel,
  claimStatusTone,
  countBy,
  coverageTypeLabel,
  expenseCategoryLabel,
  formatMoney,
  policyProgress,
  primaryCurrency,
  reimbursableOwed,
  ytdOutOfPocket,
  type Expense,
  type Policy,
} from "./insurance";

// Twin of Android ui/InsuranceScreen.kt insurance helpers — keep the labels/tones and the
// deductible/out-of-pocket math in sync.

function exp(date: string, amount: number, extra: Partial<Expense> = {}): Expense {
  return {
    id: `e-${date}-${amount}`,
    member_id: null,
    policy_id: null,
    claim_id: null,
    document_id: null,
    expense_date: date,
    category: "copay",
    reimbursable: false,
    amount,
    created_at: "2026-01-01T00:00:00Z",
    ...extra,
  } as Expense;
}

describe("labels & tones", () => {
  it("claim status labels + tone buckets", () => {
    expect(claimStatusLabel("partially_approved")).toBe("Partially approved");
    expect(claimStatusLabel("in_review")).toBe("In review");
    expect(claimStatusTone("paid")).toBe("good");
    expect(claimStatusTone("denied")).toBe("bad");
    expect(claimStatusTone("appealed")).toBe("warn");
    expect(claimStatusTone("submitted")).toBe("neutral");
  });
  it("expense category + coverage labels", () => {
    expect(expenseCategoryLabel("copay")).toBe("Copay");
    expect(expenseCategoryLabel("coinsurance")).toBe("Coinsurance");
    expect(coverageTypeLabel("dental")).toBe("Dental");
    expect(coverageTypeLabel(null)).toBe("");
  });
});

describe("formatMoney", () => {
  it("nullish → em dash", () => {
    expect(formatMoney(null)).toBe("—");
    expect(formatMoney(undefined)).toBe("—");
  });
  it("ISO currency code uses currency formatting", () => {
    expect(formatMoney(1234.5, "USD")).toMatch(/1,234\.5/);
    expect(formatMoney(1234.5, "USD")).toMatch(/\$/);
  });
  it("a symbol / non-code is prefixed as-is", () => {
    expect(formatMoney(50, "£")).toBe("£50");
    expect(formatMoney(50, "")).toBe("50");
  });
});

describe("tracker math", () => {
  const expenses = [
    exp("2026-03-01", 100, { policy_id: "p1" }),
    exp("2026-06-01", 250, { policy_id: "p1" }),
    exp("2026-06-02", 40), // no policy
    exp("2025-12-31", 999, { policy_id: "p1" }), // last year — excluded
  ];

  it("ytdOutOfPocket totals the year, optionally scoped to a policy", () => {
    expect(ytdOutOfPocket(expenses, 2026)).toBe(390); // 100+250+40
    expect(ytdOutOfPocket(expenses, 2026, "p1")).toBe(350); // 100+250
    expect(ytdOutOfPocket(expenses, 2025)).toBe(999);
  });

  it("reimbursableOwed = reimbursable amount minus what's been reimbursed", () => {
    const rows = [
      exp("2026-01-01", 100, { reimbursable: true, reimbursed_amount: 30 }),
      exp("2026-01-02", 50, { reimbursable: true }), // nothing reimbursed yet
      exp("2026-01-03", 999, { reimbursable: false }), // not claimable
    ];
    expect(reimbursableOwed(rows)).toBe(120); // (100-30) + 50
  });

  it("policyProgress clamps deductible/OOP percentages to [0,1]", () => {
    const p = { id: "p1", deductible: 500, out_of_pocket_max: 300 } as Policy;
    const prog = policyProgress(p, expenses, 2026);
    expect(prog.ytd).toBe(350);
    expect(prog.deductiblePct).toBeCloseTo(0.7); // 350/500
    expect(prog.oopPct).toBe(1); // 350/300 → clamped to 1
  });

  it("policyProgress returns null pcts when no deductible/OOP set", () => {
    const prog = policyProgress({ id: "p1" } as Policy, expenses, 2026);
    expect(prog.deductiblePct).toBeNull();
    expect(prog.oopPct).toBeNull();
  });
});

describe("helpers", () => {
  it("countBy groups by key", () => {
    expect(countBy(["a", "b", "a"], (x) => x)).toEqual({ a: 2, b: 1 });
  });
  it("primaryCurrency picks the most common non-blank currency", () => {
    expect(primaryCurrency([{ currency: "USD" }, { currency: "USD" }, { currency: "EUR" }])).toBe("USD");
    expect(primaryCurrency([{ currency: "" }, {}])).toBe("");
  });
});
