import { withAbortSignals } from "@/lib/abortSignals";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFeatureReadGate } from "@/lib/featureFlags";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, isUnreachable } from "@/lib/api";
import { sectionReadError } from "@/lib/readState";
import { explanationReadFlags, recordExplanationKey } from "@/lib/recordExplanations";
import { recordExplanationDate, recordExplanationTitle } from "@/lib/recordExplanationPresentation";
import type { Schemas } from "@/lib/schema";
import { readDidNotComeBack } from "@/lib/readFailure";
import { RelatedOptionLabel, type RelatedSourceOption } from "./RelatedRecordPicker";
import { SourceSelection } from "./SourceSelection";

export function ComparisonPicker({familyId, primary, options, sessionKey, maxCharacters, maxBlocks, onCreated, onLoadMore, open, suspended, readError}: {
  open: boolean; suspended: boolean; readError?: ReactNode;
  familyId: string; primary: Schemas["SourceSnapshot"]; options: RelatedSourceOption[]; sessionKey: readonly string[];
  maxCharacters: number; maxBlocks: number; onCreated: (id: string) => void; onLoadMore?: () => void;
}) {
  useFormatPreferences();
  const [earlier, setEarlier] = useState<Schemas["SourceRef"] | null>(null);
  const [primaryIds, setPrimaryIds] = useState(primary.blocks.map(block => block.id));
  const [earlierIds, setEarlierIds] = useState<string[] | null>(null);
  const [search, setSearch] = useState("");
  const [count, setCount] = useState(3);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const preview = useFeatureQuery(explanationReadFlags(earlier), {
    queryKey: ["record-explanation-source", familyId, earlier?.kind, earlier?.id, ...sessionKey],
    queryFn: ({signal}) => api.recordExplanationSource(familyId, earlier!, signal), enabled: open && !!earlier,
  });
  const snapshot = !preview.isFetching && !preview.isError && preview.data?.source?.member_id === primary.member_id ? preview.data.source : null;
  const authorizationDenied = !preview.isFetching && (preview.isError ||
    (preview.isSuccess && (!preview.data?.source || preview.data.source.member_id !== primary.member_id)));
  const liveAuthorizationDenied = useRef(authorizationDenied); liveAuthorizationDenied.current = authorizationDenied;
  const selectedEarlier = earlierIds ?? preview.data?.source?.blocks.map(block => block.id) ?? [];
  const ids = [...primaryIds, ...selectedEarlier];
  const identity = recordExplanationKey(familyId, primary.source, earlier ? [earlier] : [], ids, true).concat(sessionKey).join("|");
  const gate = useFeatureReadGate([...explanationReadFlags(primary.source), ...explanationReadFlags(earlier)], `${identity}|${open}`);
  const liveIdentity = useRef(identity); liveIdentity.current = identity;
  useEffect(() => () => {controller.current?.abort();}, []);
  useEffect(() => {controller.current?.abort(); setPending(false); setError(null);}, [identity, authorizationDenied]);
  useEffect(() => {if (!open) {controller.current?.abort(); setPending(false); setError(null);}}, [open]);
  const chars = [primary, ...(snapshot ? [snapshot] : [])].flatMap(item => item.blocks).filter(block => ids.includes(block.id)).reduce((n, block) => n + Array.from(block.text).length, 0);
  const valid = !!snapshot && !!primaryIds.length && !!selectedEarlier.length && ids.length <= maxBlocks && chars <= maxCharacters;
  const candidates = options.filter(option => option.memberId === primary.member_id && option.title.toLowerCase().includes(search.toLowerCase()));
  async function compare() {
    if (!valid || !earlier) return;
    const requestIdentity = identity, abort = new AbortController();
    controller.current?.abort(); controller.current = abort; setPending(true); setError(null);
    try {
      gate.assertCurrent();
      if (!open || gate.scopeKey[3] !== familyId) return;
      const out = await gate.guard(() => withAbortSignals([abort.signal, gate.signal], signal => api.createRecordExplanation(familyId, {source: primary.source, related_sources: [earlier], block_ids: ids, mode: "basic", comparison: true, refresh: false}, signal)))();
      if (!abort.signal.aborted && liveIdentity.current === requestIdentity && !liveAuthorizationDenied.current) onCreated(out.id);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      // An answer that never came says so (offline, or it may have been saved); "could not be
      // saved" is for DossierMD refusing it.
      if (!abort.signal.aborted && liveIdentity.current === requestIdentity) setError(isUnreachable(err) ? (err as Error).message : "The comparison could not be saved. Try again.");
    }
    finally {if (!abort.signal.aborted && liveIdentity.current === requestIdentity) setPending(false);}
  }
  if (!open || suspended) return null;
  return <section className="space-y-3 rounded-lg border p-3" aria-label="Compare records">
    <h3 className="font-semibold">Compare with an earlier record</h3>
    <p className="text-sm">Current: {recordExplanationTitle(primary).title} · {recordExplanationDate(primary)}</p>
    <p className="text-xs text-muted-foreground">Choose one record explicitly. This compares recorded values or literal text; a difference does not mean improvement.</p>
    <Input type="search" aria-label="Search comparison records" placeholder="Search loaded records" value={search} onChange={event => {setSearch(event.target.value); setCount(3);}} />
    <fieldset><legend className="text-sm font-semibold">Earlier record</legend>{candidates.filter((option, index) => index < count || option.source.id === earlier?.id && option.source.kind === earlier?.kind).map(option => <label key={`${option.source.kind}:${option.source.id}`} className="flex gap-2 p-2">
      <input type="radio" name="comparison-record" checked={earlier?.id === option.source.id && earlier.kind === option.source.kind} onChange={() => {setEarlier(option.source); setEarlierIds(null);}} /><RelatedOptionLabel option={option} />
    </label>)}</fieldset>
    {readError}
    {candidates.length > count && <Button variant="ghost" onClick={() => setCount(count + 10)}>Show more comparison records</Button>}
    {onLoadMore && <Button variant="ghost" onClick={onLoadMore}>Load more records</Button>}
    <SourceSelection source={primary} selected={primaryIds} onChange={setPrimaryIds} />
    {snapshot && <><p className="text-sm">Earlier selection: {recordExplanationTitle(snapshot).title} · {recordExplanationDate(snapshot)}</p><SourceSelection source={snapshot} selected={selectedEarlier} onChange={setEarlierIds} /></>}
    {preview.isFetching && <p role="status">Checking the selected record…</p>}
    {earlier && !preview.isFetching && !snapshot && (preview.isError && readDidNotComeBack(preview.error)
      ? <PollReadError message={sectionReadError("the earlier record")} onRetry={() => void preview.refetch().catch(() => {})} checking={false} />
      : <p role="alert">This record is unavailable for comparison.</p>)}
    {snapshot && !valid && <p role="alert">Select evidence from both records within the {maxBlocks} part and {maxCharacters.toLocaleString()} character limits.</p>}
    {error && <p role="alert">{error}</p>}
    <Button disabled={!valid || pending} onClick={() => void compare()}>{pending ? "Preparing comparison…" : "Compare selected records"}</Button>
  </section>;
}
