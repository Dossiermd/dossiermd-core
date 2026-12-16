import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { sessionEpoch } from "@/lib/api";
import { useId, useRef } from "react";
import { useEffect } from "react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { LoadError } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { hubPath } from "@/lib/hubEditor";
import { HubCopy } from "@/lib/hubs";
import type { HubCreate } from "@/lib/hubTypes";
import { useOffline } from "@/lib/offlineState";
import { useHubCapability, useHubTemplates, useInvalidateHubs } from "@/lib/useHubs";
import { useFeatureReadGate } from "@/lib/featureFlags";

/** "New hub" (blank, then straight into edit mode) or "Start from a template" (a free-standing
 *  copy of a built-in layout). Gated by the caller on `hub_builder` + WriteGate. */
export function NewHubDialog({
  familyId,
  memberId,
  mode,
  trigger,
}: {
  familyId: string;
  memberId: string;
  mode: "blank" | "template";
  trigger: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const { canEdit, canBuild } = useHubCapability();
  const gate = useFeatureReadGate(["hub_builder"], `${familyId}|${memberId}|${canEdit}`);
  const offline = useOffline();
  const available = canBuild && !offline;
  const [title, setTitle] = useState("");
  const { user } = useAuth();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const navigate = useNavigate();
  const invalidate = useInvalidateHubs();
  const templates = useHubTemplates(familyId, open && available && mode === "template");
  const create = useFormWrite<HubCreate, Awaited<ReturnType<typeof api.createHub>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "hubs" },
    send: gate.guardRead(async (snapshot) => ({ outcome: "confirmed", result: await api.createHub(snapshot.owner.familyId, snapshot.owner.subjectId, snapshot.body, { idempotencyKey: snapshot.key }) })),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      invalidate(snapshot.owner.familyId); setOpen(false); setTitle("");
      navigate(snapshot.body.mode === "blank" ? `${hubPath(ack.result.id)}?edit=1` : hubPath(ack.result.id));
    },
  });
  const currentCreate = useRef(create); currentCreate.current = create;
  useEffect(() => {
    if (!gate.allowed) return;
    const retire = () => { currentCreate.current.clear(); setOpen(false); setTitle(""); setConfirmLeave(false); };
    const signal = gate.signal;
    signal.addEventListener("abort", retire);
    return () => signal.removeEventListener("abort", retire);
  }, [gate.signal, gate.allowed]);
  const submit = (body: HubCreate) => {
    if (!available) return;
    try { gate.assertAvailable(); } catch { return; }
    create.correct(body); void create.submit(body);
  };
  useEffect(() => { setTitle(""); setConfirmLeave(false); }, [familyId, memberId, user?.id]);
  useEffect(() => {
    const clear = () => { setTitle(""); setOpen(false); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  if (!canEdit || !gate.allowed || (!canBuild && !create.snapshot && !open)) return null;
  if (!available && !create.snapshot && !open) return <>{trigger}</>;
  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && create.busy) return;
        if (!o && create.snapshot) { setConfirmLeave(true); return; }
        setOpen(o);
        if (!o) {
          setTitle("");
          create.clear();
        }
      }}
    >
      <DialogTrigger asChild>{trigger}</DialogTrigger>
      <DialogContent>
        <fieldset disabled={create.editsLocked} aria-describedby={errorId} className="min-w-0">
        <DialogHeader>
          <DialogTitle>{mode === "blank" ? HubCopy.newHub : HubCopy.startFromTemplate}</DialogTitle>
          <DialogDescription>
            {mode === "blank"
              ? HubCopy.blankHubBody
              : HubCopy.templateBody}
          </DialogDescription>
        </DialogHeader>
        {mode === "blank" ? (
          <form
            className="mt-2 space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (title.trim()) submit({ mode: "blank", title: title.trim() });
            }}
          >
            <Field label="Name" htmlFor="new-hub-title">
              <Input id="new-hub-title" value={title} maxLength={120} placeholder="e.g. Marathon prep" onChange={(e) => setTitle(e.target.value)} />
            </Field>
            <Button type="submit" className="w-full" disabled={!available || !title.trim() || create.editsLocked}>
              {HubCopy.newHub}
            </Button>
          </form>
        ) : (
          <div className="mt-2 grid gap-2">
            {templates.isPending && <p role="status">{HubCopy.loadingTemplates}</p>}
            {templates.isError && <LoadError variant="inline" title={HubCopy.templatesReadError} onRetry={() => void templates.refetch()} />}
            {templates.isSuccess && templates.data.length === 0 && <p>{HubCopy.noTemplates}</p>}
            {(templates.isSuccess ? templates.data : []).map((t) => (
              <Button
                key={t.key}
                variant="outline"
                className="justify-start"
                disabled={!available || create.editsLocked}
                onClick={() => submit({ mode: "template", template_key: t.key })}
              >
                {t.label}
              </Button>
            ))}
          </div>
        )}
        </fieldset>
        <FormWriteError id={errorId} write={create} onRetry={create.retry} onStartNewAfterReview={create.startNewAfterReview} />
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form" cancelLabel="Keep editing" onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
