import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { historyWindow, type CompleteHistory, type HistoryRead } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { useId } from "react";
import { useRef } from "react";
import { useEffect } from "react";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { BellPlus, Coins, FileText, Pencil, Shield, ShieldCheck, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/PageHeader";
import { AttachedFileLink } from "@/components/insurance/AttachedFileLink";
import { InsuranceClaimDialog } from "@/components/insurance/InsuranceClaimDialog";
import { DialogShell, ListsWaitDialog, MemberSelect, num } from "@/components/insurance/InsuranceDialogShell";
import { MedicalExpenseDialog } from "@/components/insurance/MedicalExpenseDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { BlurredPreview, EmptyState, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import {
  claimStatusLabel,
  claimStatusTone,
  countBy,
  COVERAGE_TYPES,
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
import { readState } from "@/lib/readState";
import { parseNumber, formatDecimalInput, formatDate } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

function daysUntil(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  const target = new Date(y, m - 1, d);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((target.getTime() - today.getTime()) / 86_400_000);
}

function renewalBadge(policy: Policy) {
  if (!policy.renewal_date) return null;
  const days = daysUntil(policy.renewal_date);
  const cls =
    days < 0
      ? "bg-red-500/10 text-red-600 dark:text-red-400"
      : days <= 30
        ? "bg-amber-500/10 text-amber-600 dark:text-amber-400"
        : "bg-muted text-muted-foreground";
  const label =
    days < 0 ? `Lapsed ${formatDate(policy.renewal_date)}` : days === 0 ? "Renews today" : `Renews in ${days} d`;
  return <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${cls}`}>{label}</span>;
}

const TONE: Record<string, string> = {
  good: "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400",
  warn: "bg-amber-500/10 text-amber-600 dark:text-amber-400",
  bad: "bg-red-500/10 text-red-600 dark:text-red-400",
  neutral: "bg-muted text-muted-foreground",
};

function StatusPill({ status }: { status: string }) {
  return (
    <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${TONE[claimStatusTone(status)]}`}>
      {claimStatusLabel(status)}
    </span>
  );
}

/**
 * Insurance hub — the care-admin "shoebox drawer" as four tabs: an Overview with the
 * deductible/out-of-pocket tracker, Policies, Claims, and out-of-pocket Expenses. Only dates,
 * claim status and expense category are Tier-0 (the server never learns amounts/insurers);
 * the tracker totals are computed here, over the decrypted data.
 */
export function InsurancePage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  // Collected histories, shared with the Inbox's record pickers under the same keys.
  const readPolicies: HistoryRead<Policy> = (page) => api.listInsurancePolicies(familyId, undefined, page);
  const readClaims: HistoryRead<Claim> = (page) => api.listInsuranceClaims(familyId, undefined, page);
  const readExpenses: HistoryRead<Expense> = (page) => api.listMedicalExpenses(familyId, undefined, page);
  const policies = useQuery({
    queryKey: ["insurance", familyId],
    queryFn: ({ signal }) => historyWindow(readPolicies, signal),
    enabled: !!familyId,
  });
  const claims = useQuery({
    queryKey: ["insurance-claims", familyId],
    queryFn: ({ signal }) => historyWindow(readClaims, signal),
    enabled: !!familyId,
  });
  const expenses = useQuery({
    queryKey: ["medical-expenses", familyId],
    queryFn: ({ signal }) => historyWindow(readExpenses, signal),
    enabled: !!familyId,
  });

  const [tab, setTab] = useState("overview");

  if (!activeUnit) return <LoadingScreen />;

  const pols = policies.data?.items ?? [];
  const clms = claims.data?.items ?? [];
  const exps = expenses.data?.items ?? [];
  // Totals and progress need every policy, claim and expense: never computed from a prefix.
  const complete = !!policies.data?.complete && !!claims.data?.complete && !!expenses.data?.complete;
  const memberName = (id: string | null | undefined) =>
    id ? (members.data?.find((m) => m.id === id)?.display_name ?? "One person") : "Whole family";

  return (
    <div>
      <PageHeader
        title="Insurance"
        description="Policies, claims and out-of-pocket costs — with a deductible tracker, so the admin drawer is never a shoebox again."
      />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-4">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="policies">Policies</TabsTrigger>
          <TabsTrigger value="claims">Claims</TabsTrigger>
          <TabsTrigger value="expenses">Expenses</TabsTrigger>
        </TabsList>

        <TabsContent value="overview">
          <OverviewTab
            policies={pols}
            claims={clms}
            expenses={exps}
            complete={complete}
            loading={policies.isLoading}
            onAddPolicy={() => setTab("policies")}
          />
        </TabsContent>
        <TabsContent value="policies" forceMount hidden={tab !== "policies"}>
          <PoliciesTab familyId={familyId} policies={pols} loading={policies.isLoading} memberName={memberName}
            more={<HistoryContinuation queryKey={["insurance", familyId]} history={policies.data} read={readPolicies} />} />
        </TabsContent>
        <TabsContent value="claims" forceMount hidden={tab !== "claims"}>
          <ClaimsTab familyId={familyId} claims={clms} policies={policies} loading={claims.isLoading} memberName={memberName}
            more={<HistoryContinuation queryKey={["insurance-claims", familyId]} history={claims.data} read={readClaims} />} />
        </TabsContent>
        <TabsContent value="expenses" forceMount hidden={tab !== "expenses"}>
          <ExpensesTab familyId={familyId} expenses={exps} policies={policies} claims={claims} loading={expenses.isLoading} memberName={memberName}
            more={<HistoryContinuation queryKey={["medical-expenses", familyId]} history={expenses.data} read={readExpenses} />} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// --- Overview ----------------------------------------------------------------

function ProgressBar({ pct, tone = "primary" }: { pct: number; tone?: "primary" | "amber" }) {
  const cls = tone === "amber" ? "bg-amber-500" : "bg-primary";
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
      <div className={`h-full ${cls}`} style={{ width: `${Math.round(pct * 100)}%` }} />
    </div>
  );
}

function OverviewTab({
  policies,
  claims,
  expenses,
  complete,
  loading,
  onAddPolicy,
}: {
  policies: Policy[];
  claims: Claim[];
  expenses: Expense[];
  complete: boolean;
  loading: boolean;
  onAddPolicy: () => void;
}) {
  if (loading) return <PageSkeleton kind="cards" rows={3} />;
  const year = new Date().getFullYear();
  const cur = primaryCurrency([...expenses, ...claims, ...policies]);
  const ytd = ytdOutOfPocket(expenses, year);
  const owed = reimbursableOwed(expenses);
  const byStatus = countBy(claims, (c) => c.status);
  const trackable = policies.filter((p) => p.deductible || p.out_of_pocket_max);
  const isEmpty = policies.length === 0 && claims.length === 0 && expenses.length === 0;

  if (!complete) return <HistoryTotalsUnavailable />;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <StatCard label={`Out-of-pocket ${year}`} value={formatMoney(ytd, cur)} />
        <StatCard label="Reimbursable owed" value={formatMoney(owed, cur)} />
        <StatCard label="Open claims" value={String(claims.filter((c) => c.status !== "paid" && c.status !== "closed").length)} />
      </div>

      {isEmpty && (
        <EmptyState
          icon={<Shield />}
          title="Track policies, claims and out-of-pocket costs"
          description="Add a policy to start tracking your deductible and reimbursables."
          action={
            <WriteGate>
              <Button onClick={onAddPolicy}>
                <ShieldCheck /> Add a policy
              </Button>
            </WriteGate>
          }
        />
      )}

      {trackable.length > 0 && (
        <SectionCard label={`Deductible & out-of-pocket · ${year}`}>
          <div className="space-y-4">
            {trackable.map((p) => {
              const prog = policyProgress(p, expenses, year);
              return (
                <div key={p.id} className="space-y-1.5">
                  <div className="flex items-center justify-between text-sm">
                    <span className="font-medium text-ink-1">
                      {p.insurer}
                      {p.coverage_type ? ` · ${coverageTypeLabel(p.coverage_type)}` : ""}
                    </span>
                    <span className="text-xs text-muted-foreground">{formatMoney(prog.ytd, p.currency || cur)} spent</span>
                  </div>
                  {prog.deductiblePct != null && (
                    <div>
                      <ProgressBar pct={prog.deductiblePct} />
                      <p className="mt-0.5 text-[11px] text-muted-foreground">
                        Deductible {formatMoney(prog.ytd, p.currency || cur)} of {formatMoney(p.deductible, p.currency || cur)} ·{" "}
                        {Math.round(prog.deductiblePct * 100)}%
                      </p>
                    </div>
                  )}
                  {prog.oopPct != null && (
                    <div>
                      <ProgressBar pct={prog.oopPct} tone="amber" />
                      <p className="mt-0.5 text-[11px] text-muted-foreground">
                        Out-of-pocket max {formatMoney(prog.ytd, p.currency || cur)} of{" "}
                        {formatMoney(p.out_of_pocket_max, p.currency || cur)} · {Math.round(prog.oopPct * 100)}%
                      </p>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </SectionCard>
      )}

      {claims.length > 0 && (
        <SectionCard label="Claims by status">
          <div className="flex flex-wrap gap-2">
            {Object.entries(byStatus).map(([s, n]) => (
              <span key={s} className={`rounded-full px-2.5 py-1 text-xs font-medium ${TONE[claimStatusTone(s)]}`}>
                {claimStatusLabel(s)} · {n}
              </span>
            ))}
          </div>
        </SectionCard>
      )}
    </div>
  );
}

function StatCard({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-3">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 truncate font-serif text-xl font-semibold text-ink-1">{value}</p>
    </div>
  );
}

// --- Policies ----------------------------------------------------------------

function PoliciesTab({
  familyId,
  policies,
  loading,
  memberName,
  more,
}: {
  familyId: string;
  policies: Policy[];
  loading: boolean;
  memberName: (id: string | null | undefined) => string;
  more: ReactNode;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<Policy | null>(null);
  const [editing, setEditing] = useState<Policy | null>(null);
  const members = useQuery({ queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId), enabled: !!familyId });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";

  const del = useMutation({
    mutationFn: (id: string) => api.deleteInsurancePolicy(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["insurance", familyId] });
      toast.success("Policy removed");
    },
    onError: () => toast.error("Could not remove policy."),
  });

  return (
    <SectionCard
      label="Policies"
      action={
        <WriteGate>
          <PolicyDialog familyId={familyId} />
        </WriteGate>
      }
    >
      {loading ? <PageSkeleton kind="list" rows={4} /> : policies.length === 0 ? (
      <BlurredPreview
        icon={<ShieldCheck />}
        title="No policies yet"
        description="Keep policy and member numbers at hand, and get a nudge before each renewal."
        sample="list"
      />
      ) : (
      <DividedList>
        {policies.map((p) => (
          <div key={p.id} className="flex items-start gap-3 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-sm font-semibold text-ink-1">{p.insurer}</p>
                {p.coverage_type && (
                  <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                    {coverageTypeLabel(p.coverage_type)}
                  </span>
                )}
                {renewalBadge(p)}
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                {p.plan_name && <span>{p.plan_name}</span>}
                {p.policy_number && <span>Policy {p.policy_number}</span>}
                {p.member_number && <span>Member {p.member_number}</span>}
                <span>{memberName(p.member_id)}</span>
                {p.deductible != null && <span>Deductible {formatMoney(p.deductible, p.currency)}</span>}
                {p.out_of_pocket_max != null && <span>OOP max {formatMoney(p.out_of_pocket_max, p.currency)}</span>}
                {p.premium != null && <span>Premium {formatMoney(p.premium, p.currency)}</span>}
              </div>
              {p.coverage_notes && <p className="mt-1 text-xs text-ink-2">{p.coverage_notes}</p>}
            </div>
            <WriteGate block>
              <div className="flex shrink-0 gap-1">
                {p.renewal_date && (
                  <PolicyRenewalReminder familyId={familyId} selfId={selfId} policy={p} />
                )}
                <Button variant="ghost" size="icon" aria-label={`Edit ${p.insurer}`} onClick={() => setEditing(p)}>
                  <Pencil />
                </Button>
                <Button variant="ghost" size="icon" aria-label={`Remove ${p.insurer}`} onClick={() => setConfirm(p)}>
                  <Trash2 />
                </Button>
              </div>
            </WriteGate>
          </div>
        ))}
      </DividedList>
      )}
      {more}
      {editing && <PolicyDialog familyId={familyId} existing={editing} open onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this policy?"
        description={confirm ? `The ${confirm.insurer} policy will be removed.` : ""}
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </SectionCard>
  );
}

// --- Claims ------------------------------------------------------------------

function ClaimsTab({
  familyId,
  claims,
  policies,
  loading,
  memberName,
  more,
}: {
  familyId: string;
  claims: Claim[];
  /** The policies read itself, not just its list: an edit waits until it is known (below). */
  policies: UseQueryResult<CompleteHistory<Policy>>;
  loading: boolean;
  memberName: (id: string | null | undefined) => string;
  more: ReactNode;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<Claim | null>(null);
  const [editing, setEditing] = useState<Claim | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => api.deleteInsuranceClaim(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["insurance-claims", familyId] });
      toast.success("Claim removed");
    },
    onError: () => toast.error("Could not remove claim."),
  });
  const pols = policies.data?.items ?? [];
  const policyName = (id: string | null | undefined) => pols.find((p) => p.id === id)?.insurer;
  // The editor seeds a policy its list doesn't hold as none, so an edit opens only once the
  // policies are known: over a list still loading, or one that failed, a save that changed only the
  // status would unlink the claim's policy. Until then the canonical wait stands in, as in the Inbox.
  const knownPolicies = readState(policies, (h) => h.items);

  return (
    <SectionCard
      label="Claims"
      action={
        <WriteGate>
          <InsuranceClaimDialog familyId={familyId} policies={pols} />
        </WriteGate>
      }
    >
      {loading ? <PageSkeleton kind="list" rows={4} /> : claims.length === 0 ? (
      <BlurredPreview
        icon={<FileText />}
        title="No claims yet"
        description="Track a claim from submission to payment — billed, allowed, insurer-paid and what you owe."
        sample="list"
      />
      ) : (
      <DividedList>
        {claims.map((c) => (
          <div key={c.id} className="flex items-start gap-3 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-sm font-semibold text-ink-1">{c.provider || "Claim"}</p>
                <StatusPill status={c.status} />
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                {c.service_date && <span>{formatDate(c.service_date)}</span>}
                {policyName(c.policy_id) && <span>{policyName(c.policy_id)}</span>}
                <span>{memberName(c.member_id)}</span>
                {c.claim_number && <span>#{c.claim_number}</span>}
                {c.billed_amount != null && <span>Billed {formatMoney(c.billed_amount, c.currency)}</span>}
                {c.insurer_paid != null && <span>Insurer {formatMoney(c.insurer_paid, c.currency)}</span>}
                {c.patient_owes != null && <span className="font-medium text-ink-2">You owe {formatMoney(c.patient_owes, c.currency)}</span>}
                {c.document_id && <AttachedFileLink documentId={c.document_id} />}
              </div>
              {c.notes && <p className="mt-1 text-xs text-ink-2">{c.notes}</p>}
            </div>
            <WriteGate block>
              <div className="flex shrink-0 gap-1">
                <Button variant="ghost" size="icon" aria-label="Edit claim" onClick={() => setEditing(c)}>
                  <Pencil />
                </Button>
                <Button variant="ghost" size="icon" aria-label="Remove claim" onClick={() => setConfirm(c)}>
                  <Trash2 />
                </Button>
              </div>
            </WriteGate>
          </div>
        ))}
      </DividedList>
      )}
      {more}
      {editing &&
        (knownPolicies.state === "known" ? (
          <InsuranceClaimDialog
            familyId={familyId}
            policies={knownPolicies.value}
            existing={editing}
            open
            onOpenChange={(o) => {
              if (!o) setEditing(null);
            }}
          />
        ) : (
          <ListsWaitDialog
            title="Edit claim"
            subject="your insurance policies"
            lists={[policies]}
            onClose={() => setEditing(null)}
          />
        ))}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this claim?"
        description="The claim will be removed."
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </SectionCard>
  );
}

// --- Expenses ----------------------------------------------------------------

function ExpensesTab({
  familyId,
  expenses,
  policies,
  claims,
  loading,
  memberName,
  more,
}: {
  familyId: string;
  expenses: Expense[];
  /** The policies and claims reads themselves: an edit waits until both are known (below). */
  policies: UseQueryResult<CompleteHistory<Policy>>;
  claims: UseQueryResult<CompleteHistory<Claim>>;
  loading: boolean;
  memberName: (id: string | null | undefined) => string;
  more: ReactNode;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<Expense | null>(null);
  const [editing, setEditing] = useState<Expense | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => api.deleteMedicalExpense(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["medical-expenses", familyId] });
      toast.success("Expense removed");
    },
    onError: () => toast.error("Could not remove expense."),
  });
  const pols = policies.data?.items ?? [];
  const clms = claims.data?.items ?? [];
  // As on the Claims tab: an edit opens only once both lists are known, or a save would unlink the
  // expense's policy or claim.
  const knownPolicies = readState(policies, (h) => h.items);
  const knownClaims = readState(claims, (h) => h.items);

  return (
    <SectionCard
      label="Out-of-pocket expenses"
      action={
        <WriteGate>
          <MedicalExpenseDialog familyId={familyId} policies={pols} claims={clms} />
        </WriteGate>
      }
    >
      {loading ? <PageSkeleton kind="list" rows={4} /> : expenses.length === 0 ? (
      <BlurredPreview
        icon={<Coins />}
        title="No expenses yet"
        description="Log copays, prescriptions and non-covered costs — and flag the ones you can claim back."
        sample="list"
      />
      ) : (
      <DividedList>
        {expenses.map((e) => (
          <div key={e.id} className="flex items-start gap-3 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-sm font-semibold text-ink-1">{formatMoney(e.amount, e.currency)}</p>
                <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">{expenseCategoryLabel(e.category)}</span>
                {e.reimbursable && (
                  <span className="rounded-full bg-sky-500/10 px-2 py-0.5 text-[11px] font-medium text-sky-600 dark:text-sky-400">
                    {e.reimbursed_amount ? "Reimbursed" : "Claimable"}
                  </span>
                )}
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                <span>{formatDate(e.expense_date)}</span>
                {e.paid_to && <span>{e.paid_to}</span>}
                <span>{memberName(e.member_id)}</span>
                {e.document_id && <AttachedFileLink documentId={e.document_id} />}
              </div>
              {e.notes && <p className="mt-1 text-xs text-ink-2">{e.notes}</p>}
            </div>
            <WriteGate block>
              <div className="flex shrink-0 gap-1">
                <Button variant="ghost" size="icon" aria-label="Edit expense" onClick={() => setEditing(e)}>
                  <Pencil />
                </Button>
                <Button variant="ghost" size="icon" aria-label="Remove expense" onClick={() => setConfirm(e)}>
                  <Trash2 />
                </Button>
              </div>
            </WriteGate>
          </div>
        ))}
      </DividedList>
      )}
      {more}
      {editing &&
        (knownPolicies.state === "known" && knownClaims.state === "known" ? (
          <MedicalExpenseDialog
            familyId={familyId}
            policies={knownPolicies.value}
            claims={knownClaims.value}
            existing={editing}
            open
            onOpenChange={(o) => {
              if (!o) setEditing(null);
            }}
          />
        ) : (
          <ListsWaitDialog
            title="Edit expense"
            subject="your insurance policies and claims"
            lists={[policies, claims]}
            onClose={() => setEditing(null)}
          />
        ))}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this expense?"
        description="The expense will be removed."
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </SectionCard>
  );
}

// --- Policy dialog -----------------------------------------------------------

function PolicyDialog({ familyId, existing, open: forcedOpen, onClose }: { familyId: string; existing?: Policy; open?: boolean; onClose?: () => void }) {
  const [open, setOpen] = useState(forcedOpen ?? false);
  const [insurer, setInsurer] = useState(existing?.insurer ?? "");
  const [planName, setPlanName] = useState(existing?.plan_name ?? "");
  const [coverageType, setCoverageType] = useState(existing?.coverage_type ?? "");
  const [policyNumber, setPolicyNumber] = useState(existing?.policy_number ?? "");
  const [memberNumber, setMemberNumber] = useState(existing?.member_number ?? "");
  const [renewalDate, setRenewalDate] = useState(existing?.renewal_date ?? "");
  const [memberId, setMemberId] = useState(existing?.member_id ?? "");
  const [premium, setPremium] = useState(existing?.premium != null ? formatDecimalInput(existing.premium) : "");
  const [deductible, setDeductible] = useState(existing?.deductible != null ? formatDecimalInput(existing.deductible) : "");
  const [oopMax, setOopMax] = useState(existing?.out_of_pocket_max != null ? formatDecimalInput(existing.out_of_pocket_max) : "");
  const [currency, setCurrency] = useState(existing?.currency ?? "");
  const [notes, setNotes] = useState(existing?.coverage_notes ?? "");
  const qc = useQueryClient();

  const reset = () => {
    setInsurer("");
    setPlanName("");
    setCoverageType("");
    setPolicyNumber("");
    setMemberNumber("");
    setRenewalDate("");
    setMemberId("");
    setPremium("");
    setDeductible("");
    setOopMax("");
    setCurrency("");
    setNotes("");
  };
  const close = () => {
    if (save.isPending || write.busy) return;
    if (!existing && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(false);
    onClose?.();
    // Create path only — edit instances remount per open and keep their prefill.
    if (!existing) reset();
  };

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const buildBody = () => {
      const clear = (s: string) => s.trim() || (existing ? "" : null);
      const body = {
        member_id: memberId || null,
        renewal_date: renewalDate || null,
        insurer: insurer.trim(),
        plan_name: clear(planName),
        coverage_type: coverageType || (existing ? "" : null),
        policy_number: clear(policyNumber),
        member_number: clear(memberNumber),
        premium: num(premium),
        deductible: num(deductible),
        out_of_pocket_max: num(oopMax),
        currency: clear(currency),
        coverage_notes: clear(notes),
      };
      return body;
  };
  const saved = () => {
      qc.invalidateQueries({ queryKey: ["insurance", familyId] });
      toast.success(existing ? "Policy updated" : "Policy added");
      setOpen(false); onClose?.(); if (!existing) reset();
  };
  const save = useMutation({
    mutationFn: () => api.updateInsurancePolicy(familyId, existing!.id, buildBody()),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save this policy. Your details are still here."),
  });
  const write = useFormWrite<Parameters<typeof api.createInsurancePolicy>[1], Awaited<ReturnType<typeof api.createInsurancePolicy>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "insurance-policies" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createInsurancePolicy(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null,
    onAcknowledged: saved,
  });
  const submit = () => {
    if (existing) { save.mutate(); return; }
    const body = buildBody();
    if (write.phase === "failed" && !write.editsLocked) write.correct(body);
    void write.submit(body);
  };
  const scope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope; reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  return (
    <>
    <DialogShell
      trigger={
        <Button>
          <ShieldCheck /> Add policy
        </Button>
      }
      existing={!!existing}
      open={open}
      onOpenChange={(o) => (o ? setOpen(true) : close())}
      title={existing ? "Edit policy" : "Add a policy"}
      onSubmit={submit}
      valid={insurer.trim() !== "" && [deductible, oopMax, premium].every((raw) => !raw.trim() || num(raw) != null)}
      pending={save.isPending || write.busy}
      locked={!existing && write.editsLocked}
      errorId={errorId}
      recovery={!existing ? <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} /> : null}
      submitLabel={existing ? "Save changes" : "Add policy"}
    >
      <Field label="Insurer" htmlFor="ip-insurer">
        <Input id="ip-insurer" required value={insurer} onChange={(e) => setInsurer(e.target.value)} placeholder="e.g. Aegis Health" />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Plan name" htmlFor="ip-plan" hint="Optional.">
          <Input id="ip-plan" value={planName} onChange={(e) => setPlanName(e.target.value)} />
        </Field>
        <Field label="Coverage" htmlFor="ip-type">
          <Select id="ip-type" value={coverageType} onChange={(e) => setCoverageType(e.target.value)}>
            <option value="">—</option>
            {COVERAGE_TYPES.map((t) => (
              <option key={t} value={t}>
                {coverageTypeLabel(t)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Policy number" htmlFor="ip-policy" hint="Optional.">
          <Input id="ip-policy" value={policyNumber} onChange={(e) => setPolicyNumber(e.target.value)} />
        </Field>
        <Field label="Member number" htmlFor="ip-member-no" hint="Optional.">
          <Input id="ip-member-no" value={memberNumber} onChange={(e) => setMemberNumber(e.target.value)} />
        </Field>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <DecimalInput label="Deductible" id="ip-ded" value={deductible} onChange={(raw) => setDeductible(raw)} error={deductible.trim() && parseNumber(deductible) == null ? "Enter a number." : undefined} />
        <DecimalInput label="Out-of-pocket max" id="ip-oop" value={oopMax} onChange={(raw) => setOopMax(raw)} error={oopMax.trim() && parseNumber(oopMax) == null ? "Enter a number." : undefined} />
        <DecimalInput label="Premium" id="ip-prem" value={premium} onChange={(raw) => setPremium(raw)} error={premium.trim() && parseNumber(premium) == null ? "Enter a number." : undefined} />
      </div>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Currency" htmlFor="ip-cur" hint="e.g. USD">
          <Input id="ip-cur" value={currency} onChange={(e) => setCurrency(e.target.value)} placeholder="USD" />
        </Field>
        <Field label="Renews on" htmlFor="ip-renewal" hint="Optional.">
          <Input id="ip-renewal" type="date" value={renewalDate} onChange={(e) => setRenewalDate(e.target.value)} />
        </Field>
        <MemberSelect familyId={familyId} value={memberId} onChange={setMemberId} />
      </div>
      <Field label="Coverage notes" htmlFor="ip-notes" hint="Optional — exclusions, excess.">
        <Textarea id="ip-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
      </Field>
    </DialogShell>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form" cancelLabel="Keep editing" onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}

function PolicyRenewalReminder({ familyId, selfId, policy }: { familyId: string; selfId: string; policy: Policy }) {
  const qc = useQueryClient();
  const remind = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: policy.id, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { qc.invalidateQueries({ queryKey: ["events", familyId] }); toast.success("Yearly renewal reminder added to the calendar"); },
  });
  const submitReminder = () => {
    const body: Schemas["EventCreate"] = { member_id: policy.member_id ?? selfId,
      event_type: "other", scheduled_for: policy.renewal_date!, title: `Insurance renewal — ${policy.insurer}`,
      recurrence_interval: 1, recurrence_unit: "year", reminder_days_before: 14 };
    remind.correct(body); void remind.submit(body);
  };
  return <div>
    <Button variant="ghost" size="icon" aria-label={`Add a renewal reminder for ${policy.insurer}`} title="Add a yearly renewal reminder"
      onClick={submitReminder} disabled={remind.editsLocked} aria-describedby={remind.error ? `policy-reminder-${policy.id}` : undefined}>
      <BellPlus />
    </Button>
    <FormWriteError id={`policy-reminder-${policy.id}`} write={remind} onRetry={remind.retry} onStartNewAfterReview={remind.startNewAfterReview} />
  </div>;
}
