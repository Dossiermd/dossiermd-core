import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BadgeCheck,
  ClipboardList,
  Download,
  FileText,
  FlaskConical,
  type LucideIcon,
  Pill,
  Quote,
  Search,
  Send,
  ShieldAlert,
  Square,
  Stethoscope,
  Syringe,
  Trash2,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Markdown } from "@/components/Markdown";
import { MemberChip } from "@/components/MemberChip";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { Dot, IconTile, SectionCard, SectionLabel, type Tone } from "@/components/ui/section";
import { ASSISTANT_UNAVAILABLE_MESSAGE, NetworkError, api, assistantChatStream, assistantConversationUnavailable } from "@/lib/api";
import { useUnitRole } from "@/lib/roles";
import type { AssistantCitation, AssistantThreadSummary, Member } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";
import { cn, downloadGeneratedFile, formatDate } from "@/lib/utils";
import { newFileId } from "@/lib/fileSafety";
import { AI_ANSWER_DISCLOSURE, showsAiDisclosure } from "@/lib/assistantDisclosure";

interface Msg {
  role: "user" | "assistant";
  content: string;
  citations?: AssistantCitation[];
  /** An answer that did not complete — the error copy, or cut off by Stop. Shown, but never sent
   *  back as `history`, nor the question that led to it (twin of Android `AssistantScreen` turns'
   *  `failed`): the server feeds a new conversation's `history` straight to the model. */
  failed?: boolean;
}

/** Shown in the grounding banner and at the end of the exported transcript. */
const ASSISTANT_DISCLAIMER =
  "Answers come only from your records and cite their sources. Not a doctor — confirm anything important with your clinician.";

/**
 * The "what you can ask" panel shown on an empty conversation — grouped by the kind of record
 * it draws on, so the first screen teaches the feature's reach instead of showing four flat
 * chips. Picking one is exactly the same code path as typing it (`send`), and NOTHING is sent
 * until the user picks: the page never auto-fires a question (that would cost tokens and open
 * the crypto boundary on every page load).
 *
 * The FIRST question of each of the first four groups is the Android twin's `SUGGESTIONS` list
 * (`ui/AssistantScreen.kt`) — keep those four in sync there.
 */
const ASK_TOPICS: { label: string; icon: LucideIcon; questions: string[] }[] = [
  {
    label: "Lab & test results",
    icon: FlaskConical,
    questions: [
      "Summarise my recent lab results",
      "Which results were outside their reference range?",
    ],
  },
  {
    label: "Medications & supplements",
    icon: Pill,
    questions: ["What medications am I taking?", "What am I meant to take in the morning?"],
  },
  {
    label: "Vaccinations",
    icon: Syringe,
    questions: ["When was my last tetanus shot?", "Which vaccinations are on record?"],
  },
  {
    label: "Allergies & conditions",
    icon: ShieldAlert,
    questions: ["What allergies are on record?", "What conditions have been diagnosed?"],
  },
  {
    label: "Visits & documents",
    icon: FileText,
    questions: [
      "What did my last appointment cover?",
      "Summarise my most recent letter from a clinician.",
    ],
  },
];

/** What grounding actually means, in plain language — shown to viewers too (they can read a
 *  conversation but not start one, so the ask panel above is write-gated and this is not). */
const HOW_IT_WORKS: { icon: LucideIcon; title: string; body: string }[] = [
  {
    icon: Search,
    title: "It reads your records, not the internet",
    body: "Documents, lab panels, medications, conditions and readings for the person you pick — nothing from outside your account.",
  },
  {
    icon: Quote,
    title: "It shows its sources",
    body: "Every answer lists the records behind it, so you can open each one and check it yourself.",
  },
  {
    icon: Stethoscope,
    title: "It isn't a clinician",
    body: "It finds and summarises what's already on file — it doesn't diagnose or prescribe. Confirm anything important with your doctor.",
  },
];

// Synthetic "whole family" option (id "") so the shared MemberChip can offer family-wide scope
// alongside individual people — matching the prior <select>'s "Everyone in the family" choice.
const EVERYONE_MEMBER: Member = {
  id: "",
  display_name: "Everyone in the family",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
};

// Contextual next questions derived from what the last answer cited (Tier-C). Client-only —
// keep in sync with the Android `followUps` in AssistantScreen.kt.
function followUpsFor(citations?: AssistantCitation[]): string[] {
  const kinds = new Set((citations ?? []).map((c) => c.kind));
  const out: string[] = [];
  if (kinds.has("medication")) out.push("Are there interactions between my medications?");
  if (kinds.has("lab_panel")) out.push("Which of my lab results are abnormal?");
  if (kinds.has("allergy")) out.push("What should I avoid given my allergies?");
  if (kinds.has("measurement")) out.push("Are my recent measurements in a healthy range?");
  if (kinds.has("immunization")) out.push("Which vaccinations am I due for?");
  out.push("What should I discuss with my doctor?");
  return out.slice(0, 3);
}

/**
 * "Ask your records" — a chat grounded ONLY in the user's own records/documents via local RAG
 * (retrieval through the crypto boundary + the swappable AI service). Conversations are
 * persisted server-side (encrypted) so history syncs across devices, can be scoped to one
 * family member, and cite their sources. Mirrors Android AssistantScreen.
 */
export function AssistantPage() {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  return <AssistantConversation key={`${user?.id}:${activeUnit?.id}`} userId={user?.id} />;
}

function AssistantConversation({ userId }: { userId?: string }) {
  const { activeUnit } = useUnit();
  // Asking creates a (server-persisted) thread, so viewers read history only.
  const { canEdit } = useUnitRole();
  const familyId = activeUnit?.id;
  const qc = useQueryClient();
  const ownerActive = useRef(true);
  const conversationGeneration = useRef(0);
  const [unavailable, setUnavailable] = useState(false);
  const unavailableIds = useRef(new Set<string>());
  // TWIN: Android AssistantScreen.kt. Freshness follows request start, never completion order.
  const listRequest = useRef(0);
  // Observe fresh results even when TanStack shares an unchanged list's identity.
  const [completedListRequest, setCompletedListRequest] = useState(0);
  const locallyCreatedThread = useRef<{ id: string; listRequest: number } | null>(null);

  const [searchParams, setSearchParams] = useSearchParams();
  const [threadId, setThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [showHistory, setShowHistory] = useState(false);
  // Member scope for a *new* conversation ("" = whole family). Locked once a thread exists.
  const [scopeMember, setScopeMember] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);

  // Deep-link: `?member=<id>&ask=<text>` (e.g. from a person page) starts a fresh, scoped
  // chat with the question pre-filled for the user to review and send. Consumed once.
  useEffect(() => {
    const member = searchParams.get("member");
    const ask = searchParams.get("ask");
    if (!member && !ask) return;
    abandonAnswer();
    if (member) setScopeMember(member);
    if (ask) setInput(ask);
    setThreadId(null);
    setMessages([]);
    setSearchParams({}, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const status = useQuery({
    queryKey: ["assistant-status", familyId],
    queryFn: () => api.assistantStatus(familyId!),
    enabled: !!familyId,
  });
  const threads = useQuery({
    queryKey: ["assistant-threads", userId, familyId],
    queryFn: async ({ signal }) => {
      const request = ++listRequest.current;
      const list = await api.listAssistantThreads(familyId!);
      if (!ownerActive.current || signal.aborted) throw new DOMException("Owner changed", "AbortError");
      setCompletedListRequest(request);
      return list.filter((t) => !unavailableIds.current.has(t.id));
    },
    enabled: !!familyId,
  });
  useEffect(() => {
    if (!assistantConversationUnavailable(threads.error)) return;
    for (const item of threads.data ?? []) unavailableIds.current.add(item.id);
    newChat();
    const detailKey = ["assistant-thread", userId, familyId];
    void qc.cancelQueries({ queryKey: detailKey });
    qc.removeQueries({ queryKey: detailKey });
    qc.setQueryData(["assistant-threads", userId, familyId], []);
    setUnavailable(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [threads.error]);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  // Hydrate messages when an existing thread is selected.
  const thread = useQuery({
    queryKey: ["assistant-thread", userId, familyId, threadId],
    queryFn: async ({ signal }) => {
      const generation = conversationGeneration.current;
      const ensureCurrent = () => {
        if (!ownerActive.current || signal.aborted || generation !== conversationGeneration.current || unavailableIds.current.has(threadId!)) {
          throw new DOMException("Conversation changed", "AbortError");
        }
      };
      try {
        ensureCurrent();
        const detail = await api.getAssistantThread(familyId!, threadId!);
        ensureCurrent();
        return detail;
      } catch (error) {
        ensureCurrent();
        throw error;
      }
    },
    enabled: !!familyId && !!threadId,
  });
  useEffect(() => {
    if (thread.error && assistantConversationUnavailable(thread.error) && threadId) {
      clearUnavailable(threadId);
    } else if (thread.data && thread.data.id === threadId) {
      setMessages(thread.data.messages.map((m) => ({ ...m })));
      scrollToEnd();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [thread.data, thread.error]);

  useEffect(() => {
    if (!threadId || !threads.data || threads.isFetching || threads.isError) return;
    if (threads.data.some((item) => item.id === threadId)) {
      locallyCreatedThread.current = null;
    } else {
      const created = locallyCreatedThread.current;
      // Only a request started after done can revoke a locally created thread.
      if (created?.id !== threadId || completedListRequest > created.listRequest) clearUnavailable(threadId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [threads.data, threads.isFetching, threads.isError, threadId, completedListRequest]);

  const activeThread = threads.data?.find((t) => t.id === threadId);
  const scopeName = threadId
    ? activeThread?.member_name
    : members.data?.find((m) => m.id === scopeMember)?.display_name;

  function scrollToEnd() {
    setTimeout(() => scrollRef.current?.scrollTo({ top: 1e9, behavior: "smooth" }), 50);
  }

  const [streaming, setStreaming] = useState(false);
  // The answer on the wire. Stop aborts it and keeps what arrived; a change of conversation or
  // leaving the page abandons it (`abandonAnswer`).
  const answerRef = useRef<AbortController | null>(null);
  // Where focus goes after a send: the Send button it came from turns into Stop.
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // Abort the answer on the wire and forget it, so nothing it does later touches the conversation
  // now on screen and the composer is free at once. "New" used to leave `streaming` set until the
  // old answer ended — up to its five-minute deadline — and that answer's tokens and error then
  // landed in whichever conversation was showing.
  function abandonAnswer() {
    const ctrl = answerRef.current;
    answerRef.current = null;
    ctrl?.abort();
    setStreaming(false);
  }
  useEffect(() => {
    ownerActive.current = true;
    return () => {
      ownerActive.current = false;
      const ctrl = answerRef.current;
      answerRef.current = null;
      ctrl?.abort();
    };
  }, []);

  // Stop ends the answer on screen at once, keeping what arrived and saying it is cut off — a Stop
  // is not a failure. Waiting for the stream to reject did not do: an answer waiting on a token
  // refresh only sees its signal once the refresh is over, up to 30 s later, and until then Stop
  // did nothing visible and the composer stayed locked.
  function stopAnswer() {
    if (!answerRef.current) return;
    abandonAnswer();
    appendToLast("\n\n*Stopped — this answer is incomplete.*");
    patchLast({ failed: true });
  }

  // Append text to the in-progress (last) assistant bubble.
  function appendToLast(text: string) {
    setMessages((m) => {
      const copy = [...m];
      const last = copy[copy.length - 1];
      if (last?.role === "assistant") copy[copy.length - 1] = { ...last, content: last.content + text };
      return copy;
    });
  }
  function patchLast(patch: Partial<Msg>) {
    setMessages((m) => {
      const copy = [...m];
      const last = copy[copy.length - 1];
      if (last?.role === "assistant") copy[copy.length - 1] = { ...last, ...patch };
      return copy;
    });
  }

  const del = useMutation({
    mutationFn: async (id: string) => {
      const generation = conversationGeneration.current;
      try {
        await api.deleteAssistantThread(familyId!, id);
      } catch (error) {
        if (ownerActive.current && generation === conversationGeneration.current && assistantConversationUnavailable(error)) {
          clearUnavailable(id);
          return;
        }
        throw error;
      }
      if (!ownerActive.current || generation !== conversationGeneration.current) return;
      qc.invalidateQueries({ queryKey: ["assistant-threads", userId, familyId] });
      if (id === threadId) newChat();
    },
    onError: () => toast.error("Could not delete conversation. Please try again."),
  });

  function clearUnavailable(id: string | null) {
    if (id) {
      unavailableIds.current.add(id);
      const key = ["assistant-thread", userId, familyId, id];
      void qc.cancelQueries({ queryKey: key, exact: true });
      qc.removeQueries({ queryKey: key, exact: true });
      qc.setQueryData<AssistantThreadSummary[]>(["assistant-threads", userId, familyId],
        (list) => list?.filter((t) => t.id !== id));
    }
    if (id === threadId) newChat();
    setUnavailable(true);
  }

  function newChat() {
    conversationGeneration.current++;
    locallyCreatedThread.current = null;
    setUnavailable(false);
    abandonAnswer();
    setThreadId(null);
    setMessages([]);
    setScopeMember("");
    setInput("");
    setShowHistory(false);
  }

  function openThread(id: string) {
    if (id === threadId) return;
    conversationGeneration.current++;
    locallyCreatedThread.current = null;
    setUnavailable(false);
    abandonAnswer();
    setThreadId(id);
    setMessages([]);
  }

  async function send(q: string) {
    const question = q.trim();
    if (!question || streaming) return;
    const history = messages
      .filter((m, i) => !m.failed && !(m.role === "user" && messages[i + 1]?.failed))
      .map((m) => ({ role: m.role, content: m.content }));
    const newThread = !threadId;
    const generation = conversationGeneration.current;
    setUnavailable(false);
    setMessages((m) => [
      ...m,
      { role: "user", content: question },
      { role: "assistant", content: "" },
    ]);
    // Asked from a button (Try again, a suggestion): a question being typed stays.
    setInput((draft) => (draft === q ? "" : draft));
    setStreaming(true);
    inputRef.current?.focus();
    scrollToEnd();
    const ctrl = new AbortController();
    answerRef.current = ctrl;
    // False once this answer was abandoned: it may no longer touch the page.
    const current = () => ownerActive.current && conversationGeneration.current === generation && answerRef.current === ctrl;
    try {
      const res = await assistantChatStream(
        familyId!,
        {
          question,
          thread_id: threadId ?? undefined,
          member_id: newThread ? scopeMember || undefined : undefined,
          history,
        },
        (text) => {
          if (!current()) return;
          appendToLast(text);
          scrollToEnd();
        },
        ctrl.signal,
      );
      if (!current()) return;
      if (newThread) {
        locallyCreatedThread.current = {
          id: res.thread_id,
          listRequest: listRequest.current,
        };
        setThreadId(res.thread_id);
      }
      qc.invalidateQueries({ queryKey: ["assistant-threads", userId, familyId] });
      patchLast({ citations: res.citations });
    } catch (error) {
      if (!current()) return;
      if (assistantConversationUnavailable(error)) {
        clearUnavailable(threadId);
        return;
      }
      const message =
        error instanceof NetworkError
          ? "Could not reach the assistant. Check your connection and try again."
          : "Something went wrong answering that. Please try again.";
      patchLast({ content: message, failed: true });
    } finally {
      if (current()) {
        answerRef.current = null;
        setStreaming(false);
        scrollToEnd();
      }
    }
  }

  function exportTranscript() {
    const body = messages
      .map((m) => {
        const who = m.role === "user" ? "You" : "Assistant";
        const cites = m.citations?.length
          ? `\n_Sources: ${m.citations.map((c) => c.source).join("; ")}_`
          : "";
        return `**${who}:** ${m.content}${cites}`;
      })
      .join("\n\n");
    const disclosure = showsAiDisclosure(status.data) ? `_${AI_ANSWER_DISCLOSURE}_\n\n` : "";
    const md = `# DossierMD assistant conversation\n\n${disclosure}${body}\n\n_${ASSISTANT_DISCLAIMER}_\n`;
    downloadGeneratedFile(newFileId(), "md", new Blob([md]));
  }

  const empty = messages.length === 0;
  const last = messages[messages.length - 1];
  const waitingFirstToken = streaming && last?.role === "assistant" && !last.content;

  // The grounding banner's status pill — provider availability, coloured by mode.
  const s = status.data;
  const statusPill: { dot: Tone; cls: string; label: string } | null = !s
    ? null
    : !s.reachable
      ? { dot: "clay", cls: "text-clay", label: "Service offline" }
      : s.chat_provider === "extractive"
        ? { dot: "steel", cls: "text-steel", label: "Grounded excerpts" }
        : { dot: "sage", cls: "text-sage", label: `AI answers (${s.chat_provider})` };

  return (
    <div className="mx-auto flex h-[calc(100vh-8rem)] w-full max-w-[760px] flex-col">
      <PageHeader
        title="Assistant"
        actions={
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setShowHistory((v) => !v)}>
              History
            </Button>
            <Button variant="outline" size="sm" onClick={newChat}>
              New
            </Button>
            {!empty && (
              <Button variant="outline" size="sm" onClick={exportTranscript}>
                <Download className="size-4" /> Export
              </Button>
            )}
          </div>
        }
      />

      {/* Grounding banner — answers are sourced only from the user's records. */}
      <div className="mb-4 rounded-xl border border-primary/25 bg-accent p-4">
        <div className="flex items-center gap-2.5">
          <span className="grid size-[30px] shrink-0 place-items-center rounded-[9px] bg-card text-primary [&_svg]:size-[18px]">
            <BadgeCheck />
          </span>
          <p className="text-sm font-semibold text-primary">Grounded in your records</p>
          <span className="flex-1" />
          {statusPill && (
            <span className={cn("flex items-center gap-1.5 text-[11px] font-semibold", statusPill.cls)}>
              <Dot tone={statusPill.dot} /> {statusPill.label}
            </span>
          )}
        </div>
        <p className="mt-2.5 text-[12px] leading-relaxed text-muted-foreground">
          {ASSISTANT_DISCLAIMER}
        </p>
        {showsAiDisclosure(s) && (
          <p className="mt-1.5 text-[12px] font-medium leading-relaxed text-foreground">{AI_ANSWER_DISCLOSURE}</p>
        )}
      </div>

      {unavailable && <p role="status" className="mb-4 text-sm text-muted-foreground">{ASSISTANT_UNAVAILABLE_MESSAGE}</p>}

      {/* Conversation history (toggled from the header). */}
      {showHistory && (
        <SectionCard label="Conversations" className="mb-4">
          {threads.data && threads.data.length > 0 ? (
            <ul className="space-y-1">
              {threads.data.map((t) => (
                <ThreadRow
                  key={t.id}
                  thread={t}
                  active={t.id === threadId}
                  onOpen={() => {
                    openThread(t.id);
                    setShowHistory(false);
                  }}
                  onDelete={() => del.mutate(t.id)}
                />
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">Your conversations will appear here.</p>
          )}
        </SectionCard>
      )}

      {/* Conversation */}
      <div ref={scrollRef} className="min-h-0 flex-1 space-y-4 overflow-y-auto pb-2">
        {empty && (
          <div className="space-y-4">
            {/* Member scope (new conversation only) */}
            {!threadId && (members.data?.length ?? 0) > 1 && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="text-[12px] font-medium text-ink-3">Ask about</span>
                <MemberChip
                  familyId={familyId!}
                  members={[EVERYONE_MEMBER, ...(members.data ?? [])]}
                  value={scopeMember}
                  onChange={setScopeMember}
                />
              </div>
            )}

            <WriteGate block>
              <SectionCard label="Try asking">
                <div className="space-y-4">
                  {ASK_TOPICS.map(({ label, icon: Icon, questions }) => (
                    <div key={label}>
                      <div className="mb-2 flex items-center gap-1.5 text-ink-3">
                        <Icon className="size-3.5 shrink-0" aria-hidden />
                        <SectionLabel>{label}</SectionLabel>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {questions.map((suggestion) => (
                          <button
                            key={suggestion}
                            type="button"
                            onClick={() => send(suggestion)}
                            className="rounded-xl border border-border bg-muted/50 px-3.5 py-2 text-left text-[13px] font-medium transition-colors hover:border-primary/40 hover:bg-accent hover:text-primary"
                          >
                            {suggestion}
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </SectionCard>
            </WriteGate>

            <SectionCard label="How this works">
              <ul className="space-y-3.5">
                {HOW_IT_WORKS.map(({ icon: Icon, title, body }) => (
                  <li key={title} className="flex gap-3">
                    <IconTile tone="steel" size={30}>
                      <Icon />
                    </IconTile>
                    <div className="min-w-0">
                      <p className="text-[13px] font-semibold">{title}</p>
                      <p className="mt-0.5 text-[12px] leading-relaxed text-muted-foreground">
                        {body}
                      </p>
                    </div>
                  </li>
                ))}
              </ul>
            </SectionCard>
          </div>
        )}

        {!empty && scopeName && (
          <p className="text-xs text-muted-foreground">Scoped to {scopeName}</p>
        )}

        <div aria-live="polite" className="space-y-4">
          {messages.map((m, i) => {
            const prevUser = i > 0 && messages[i - 1]?.role === "user" ? messages[i - 1].content : null;
            const canRetry =
              canEdit && !streaming && i === messages.length - 1 && m.role === "assistant" && m.failed && !!prevUser;
            return (
              <MessageBubble
                key={i}
                msg={m}
                onRetry={canRetry && prevUser ? () => void send(prevUser) : undefined}
              />
            );
          })}
        </div>
        {(waitingFirstToken || (threadId && thread.isLoading)) && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Spinner className="size-4" /> Searching your records…
          </div>
        )}

        {/* Contextual follow-ups after the latest answer. */}
        {canEdit && !streaming && last?.role === "assistant" && last.content && !last.failed && (
          <div className="flex flex-wrap gap-2 pt-1">
            {followUpsFor(last.citations).map((suggestion) => (
              <button
                key={suggestion}
                type="button"
                onClick={() => send(suggestion)}
                className="rounded-xl border border-border bg-card px-4 py-2.5 text-[13px] font-medium transition-colors hover:bg-muted"
              >
                {suggestion}
              </button>
            ))}
          </div>
        )}
      </div>

      {canEdit ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
          className="mt-4 flex items-end gap-2.5 border-t border-border pt-4"
        >
          <label htmlFor="assistant-input" className="sr-only">
            Ask about your records
          </label>
          <textarea
            ref={inputRef}
            id="assistant-input"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
            rows={1}
            placeholder="Ask about your records…"
            className="max-h-32 min-h-[48px] flex-1 resize-none rounded-xl border border-input bg-card px-4 py-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
          {streaming ? (
            <Button
              // Its own node, not Send's reused: a focused Send's second Enter / Space (click count
              // 0, so the guard below can't see it) would otherwise land here and stop the answer.
              key="stop"
              type="button"
              size="icon"
              variant="outline"
              className="size-12 shrink-0 rounded-xl"
              // Stop takes Send's place, so the second click of a double-clicked Send lands here
              // (click count 2) and must not stop the answer it has just asked for.
              onClick={(e) => {
                if (e.detail < 2) stopAnswer();
              }}
              aria-label="Stop answering"
            >
              <Square className="size-5" />
            </Button>
          ) : (
            <Button
              key="send"
              type="submit"
              size="icon"
              className="size-12 shrink-0 rounded-xl"
              disabled={!input.trim() || streaming}
              aria-label="Send"
            >
              <Send className="size-5" />
            </Button>
          )}
        </form>
      ) : (
        <p className="mt-4 border-t border-border pt-4 text-center text-sm text-muted-foreground">
          You have view-only access — you can read conversations but not ask new questions.
        </p>
      )}
    </div>
  );
}

function ThreadRow({
  thread,
  active,
  onOpen,
  onDelete,
}: {
  thread: AssistantThreadSummary;
  active: boolean;
  onOpen: () => void;
  onDelete: () => void;
}) {
  useFormatPreferences();
  const [confirm, setConfirm] = useState(false);
  return (
    <li
      className={cn(
        "group flex items-center gap-1 rounded-lg px-2 py-1.5 text-sm transition-colors hover:bg-muted",
        active && "bg-muted",
      )}
    >
      <button type="button" onClick={onOpen} className="min-w-0 flex-1 text-left">
        <span className="block truncate font-semibold">{thread.title || "New conversation"}</span>
        <span className="block truncate text-xs text-muted-foreground">
          {thread.member_name ? `${thread.member_name} · ` : ""}
          {formatDate(thread.updated_at)}
        </span>
      </button>
      <WriteGate>
        <button
          type="button"
          aria-label="Delete conversation"
          onClick={() => setConfirm(true)}
          className="shrink-0 rounded p-1 text-muted-foreground opacity-0 transition-opacity hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
        >
          <Trash2 className="size-3.5" />
        </button>
      </WriteGate>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Delete conversation?"
        description="This permanently removes this conversation and its messages."
        confirmLabel="Delete"
        destructive
        onConfirm={() => {
          setConfirm(false);
          onDelete();
        }}
      />
    </li>
  );
}

function MessageBubble({ msg, onRetry }: { msg: Msg; onRetry?: () => void }) {
  const isUser = msg.role === "user";
  // While streaming, the assistant bubble starts empty — the "Searching…" indicator covers
  // that gap, so don't draw an empty card until the first token lands.
  if (!isUser && !msg.content && !msg.citations?.length) return null;
  return (
    <div className={cn("flex flex-col gap-2", isUser ? "items-end" : "items-start")}>
      <div
        className={cn(
          "max-w-[85%] px-4 py-3 text-sm leading-relaxed",
          isUser
            ? "whitespace-pre-wrap rounded-[18px_18px_6px_18px] bg-primary text-primary-foreground"
            : msg.failed
              ? "rounded-[18px_18px_18px_6px] border border-destructive/30 bg-card shadow-card"
              : "rounded-[18px_18px_18px_6px] border border-border bg-card shadow-card",
        )}
      >
        {isUser ? msg.content : <Markdown>{msg.content}</Markdown>}
        {onRetry && (
          <div className="mt-2">
            <Button type="button" variant="outline" size="sm" onClick={onRetry}>
              Try again
            </Button>
          </div>
        )}
      </div>
      {msg.citations && msg.citations.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {msg.citations.map((c) => (
            <CitationChip key={`${c.kind}-${c.source_id}`} citation={c} />
          ))}
        </div>
      )}
    </div>
  );
}

/** A source chip. Documents link straight to the standard viewer (`/documents/:id`); other
 *  kinds (records) show as a non-link label since they have no standalone route. */
function CitationChip({ citation: c }: { citation: AssistantCitation }) {
  const Icon = c.kind === "document" ? FileText : ClipboardList;
  const inner = (
    <>
      <Icon className="size-3.5 shrink-0" /> {c.source}
    </>
  );
  const base =
    "inline-flex items-center gap-1.5 rounded-lg bg-steel-tint px-2.5 py-1 text-[11.5px] font-semibold text-steel";
  if (c.kind === "document") {
    return (
      <Link to={`/documents/${c.source_id}`} className={cn(base, "transition-opacity hover:opacity-80")} title="Open document">
        {inner}
      </Link>
    );
  }
  return <span className={base}>{inner}</span>;
}
