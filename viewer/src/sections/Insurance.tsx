import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Insurance — the policies, the claims made against them, and what it all cost.
 *
 * The money formatting, the status vocabulary and the tracker maths are the app's
 * (`@/lib/insurance`: `formatMoney`, `primaryCurrency`, `claimStatusLabel`/`Tone`,
 * `coverageTypeLabel`, `expenseCategoryLabel`, `policyProgress`, `ytdOutOfPocket`,
 * `reimbursableOwed`).
 *
 * "Year to date" is the app's frame; an archive has no running year, so the totals are
 * given per CALENDAR YEAR — every year the archive holds expenses for — and the policy
 * progress is shown against the export's own year, labelled as such.
 *
 * A claim or expense with an attached file links it with the app's own `AttachedFileLink`
 * ("Attached file"), but only when this archive carries that document: offline there is
 * nothing to fetch it from.
 */
import { AttachedFileLink } from "@/components/insurance/AttachedFileLink";
import {
  claimStatusLabel,
  claimStatusTone,
  coverageTypeLabel,
  expenseCategoryLabel,
  formatMoney,
  policyProgress,
  primaryCurrency,
  reimbursableOwed,
  ytdOutOfPocket,
  type Claim,
  type Expense,
  type Policy,
} from "@/lib/insurance";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { StatusPill } from "@dossiermd/shared/ui/section";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Wallet } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useBoot, useDataset, useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

const TONE: Record<"good" | "warn" | "bad" | "neutral", string> = {
  good: "bg-sage-tint text-sage",
  warn: "bg-ochre-tint text-ochre",
  bad: "bg-clay-tint text-clay",
  neutral: "bg-muted text-muted-foreground",
};

export function Insurance() {
  useFormatPreferences();
  const boot = useBoot();
  const { memberId } = useMemberScope();
  const { rows: policies, status } = useMemberRows("insurance_policies", memberId);
  const { rows: claims, status: claimsStatus } = useMemberRows("insurance_claims", memberId);
  const { rows: expenses, status: expensesStatus } = useMemberRows("medical_expenses", memberId);
  // Not member-scoped: a family-wide claim's file belongs to someone, and the document page
  // opens it whoever the picker is on.
  const { rows: documents } = useDataset("documents");
  const archived = useMemo(() => new Set(documents.map((d) => d.id)), [documents]);
  // On its own line under the cell's text, at the cell's small size.
  const attached = (documentId: string | null) =>
    documentId && archived.has(documentId) ? (
      <AttachedFileLink documentId={documentId} className="mt-0.5 flex w-fit text-xs" />
    ) : null;

  const exportYear = Number((boot?.manifest.created_at ?? "").slice(0, 4)) || null;
  const currency = primaryCurrency([...(expenses as Expense[]), ...(claims as Claim[])]);
  const owed = reimbursableOwed(expenses as Expense[]);
  const years = useMemo(() => expenseYears(expenses as Expense[]), [expenses]);
  const empty = policies.length === 0 && claims.length === 0 && expenses.length === 0;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Insurance"
        subtitle="Policies, claims and what medical care actually cost, as recorded in this archive."
      />
      {empty ? (
        <SectionEmpty
          status={[status, claimsStatus, expensesStatus]}
          icon={<Wallet />}
          loading="Loading policies…"
          title="No insurance in this archive"
          description="Policies, claims and expenses recorded in the app appear here with their totals."
        />
      ) : (
        <div className="space-y-8">
          {policies.length > 0 && (
            <section aria-labelledby="insurance-policies">
              <h2
                id="insurance-policies"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Policies
              </h2>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                {(policies as Policy[]).map((policy) => (
                  <PolicyCard
                    key={policy.id}
                    policy={policy}
                    expenses={expenses as Expense[]}
                    year={exportYear}
                  />
                ))}
              </div>
            </section>
          )}

          {claims.length > 0 && (
            <section aria-labelledby="insurance-claims">
              <h2
                id="insurance-claims"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Claims
              </h2>
              <div className="mt-3">
                <Table>
                  <THead>
                    <TR>
                      <TH>Service</TH>
                      <TH>Provider</TH>
                      <TH align="right">Billed</TH>
                      <TH align="right">Insurer paid</TH>
                      <TH align="right">You owed</TH>
                      <TH>Status</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {[...(claims as Claim[])]
                      .sort((a, b) => (b.service_date ?? "").localeCompare(a.service_date ?? ""))
                      .map((claim) => (
                        <TR key={claim.id}>
                          <TD>
                            {claim.description || claim.claim_number || "Claim"}
                            {claim.service_date && (
                              <span className="block text-xs text-muted-foreground">
                                {formatDate(claim.service_date)}
                              </span>
                            )}
                            {attached(claim.document_id)}
                          </TD>
                          <TD>{claim.provider || "—"}</TD>
                          <TD align="right" className="tabular-nums">
                            {formatMoney(claim.billed_amount, claim.currency)}
                          </TD>
                          <TD align="right" className="tabular-nums">
                            {formatMoney(claim.insurer_paid, claim.currency)}
                          </TD>
                          <TD align="right" className="tabular-nums">
                            {formatMoney(claim.patient_owes, claim.currency)}
                          </TD>
                          <TD>
                            <StatusPill className={TONE[claimStatusTone(claim.status)]}>
                              {claimStatusLabel(claim.status)}
                            </StatusPill>
                          </TD>
                        </TR>
                      ))}
                  </TBody>
                </Table>
              </div>
            </section>
          )}

          {expenses.length > 0 && (
            <section aria-labelledby="insurance-expenses">
              <h2
                id="insurance-expenses"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Expenses
              </h2>
              <Card className="mt-3 p-4">
                <p className="text-sm">
                  {years
                    .map(
                      (year) =>
                        `${year}: ${formatMoney(
                          ytdOutOfPocket(expenses as Expense[], year),
                          currency,
                        )}`,
                    )
                    .join(" · ")}
                </p>
                {owed > 0 && (
                  <p className="mt-1 text-sm text-muted-foreground">
                    {formatMoney(owed, currency)} was still marked reimbursable but unclaimed
                    when this archive was exported.
                  </p>
                )}
              </Card>
              <div className="mt-3">
                <Table>
                  <THead>
                    <TR>
                      <TH>Date</TH>
                      <TH>What</TH>
                      <TH>Category</TH>
                      <TH>Paid to</TH>
                      <TH align="right">Amount</TH>
                      <TH align="right">Reimbursed</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {[...(expenses as Expense[])]
                      .sort((a, b) => b.expense_date.localeCompare(a.expense_date))
                      .map((expense) => (
                        <TR key={expense.id}>
                          <TD>{formatDate(expense.expense_date)}</TD>
                          <TD>
                            {expense.description || "—"}
                            {attached(expense.document_id)}
                          </TD>
                          <TD>{expenseCategoryLabel(expense.category)}</TD>
                          <TD>{expense.paid_to || "—"}</TD>
                          <TD align="right" className="tabular-nums">
                            {formatMoney(expense.amount, expense.currency)}
                          </TD>
                          <TD align="right" className="tabular-nums">
                            {expense.reimbursable
                              ? formatMoney(expense.reimbursed_amount ?? 0, expense.currency)
                              : "—"}
                          </TD>
                        </TR>
                      ))}
                  </TBody>
                </Table>
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

function PolicyCard({
  policy,
  expenses,
  year,
}: {
  policy: Policy;
  expenses: Expense[];
  year: number | null;
}) {
  useFormatPreferences();
  const progress = year ? policyProgress(policy, expenses, year) : null;
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold">{policy.insurer}</span>
        {policy.plan_name && (
          <span className="text-sm text-muted-foreground">{policy.plan_name}</span>
        )}
        <span className="text-xs uppercase tracking-[0.1em] text-ink-3">
          {coverageTypeLabel(policy.coverage_type)}
        </span>
      </div>
      <dl className="mt-2 grid gap-x-6 gap-y-1">
        {policy.policy_number && <Line label="Policy" value={policy.policy_number} />}
        {policy.member_number && <Line label="Member" value={policy.member_number} />}
        {policy.premium != null && (
          <Line label="Premium" value={formatMoney(policy.premium, policy.currency)} />
        )}
        {policy.deductible != null && (
          <Line label="Deductible" value={formatMoney(policy.deductible, policy.currency)} />
        )}
        {policy.out_of_pocket_max != null && (
          <Line
            label="Out-of-pocket max"
            value={formatMoney(policy.out_of_pocket_max, policy.currency)}
          />
        )}
        {policy.renewal_date && <Line label="Renews" value={formatDate(policy.renewal_date)} />}
      </dl>
      {progress && (
        <p className="mt-2 text-xs text-ink-3">
          {formatMoney(progress.ytd, policy.currency)} of {year} expenses were attributed to this
          policy
          {progress.deductiblePct != null &&
            ` — ${Math.round(progress.deductiblePct * 100)}% of the deductible`}
          .
        </p>
      )}
      {policy.coverage_notes && (
        <p className="mt-1 text-sm text-muted-foreground">{policy.coverage_notes}</p>
      )}
    </Card>
  );
}

function Line({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate font-medium tabular-nums">{value}</dd>
    </div>
  );
}

/** Every calendar year the archive holds expenses for, newest first. */
function expenseYears(expenses: Expense[]): number[] {
  const years = new Set(expenses.map((e) => Number(e.expense_date.slice(0, 4))));
  return [...years].filter((y) => Number.isFinite(y)).sort((a, b) => b - a);
}
