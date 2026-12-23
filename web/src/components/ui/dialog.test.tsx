import { createRef, StrictMode, useState, type ComponentProps } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Dialog, DialogClose, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "./dialog";
import { DialogFocusScope, focusFirstAvailable } from "@dossiermd/shared/ui/focus";
import { ConfirmDialog } from "./confirm-dialog";

afterEach(cleanup);

function Content(props: ComponentProps<typeof DialogContent>) {
  return <DialogContent aria-describedby={undefined} {...props}>
    <DialogHeader><DialogTitle>Record a measurement</DialogTitle></DialogHeader>
    <input aria-label="Value" />
    <DialogClose>Cancel</DialogClose>
    {props.children}
  </DialogContent>;
}

async function closeDialog(name = "Cancel") {
  fireEvent.click(screen.getByRole("button", { name }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

it("returns a trigger-less dialog to the explicit launcher after Escape", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const heading = createRef<HTMLHeadingElement>();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <h1 ref={heading} tabIndex={-1}>Readings</h1>
      <button ref={launcher} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={launcher} fallbackFocusRef={heading}>
        <Content />
      </Dialog>
    </>;
  }
  render(<Fixture />);
  launcher.current!.focus();
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(document.activeElement).not.toBe(document.body);
});

it.each(["Cancel", "Close"])("ordinaryTriggerRestoresAfterCancelAndClose: %s", async (name) => {
  const trigger = createRef<HTMLButtonElement>();
  render(<>
    <button>Other action</button>
    <Dialog>
      <DialogTrigger ref={trigger} asChild><button>Log reading</button></DialogTrigger>
      <Content />
    </Dialog>
  </>);
  screen.getByRole("button", { name: "Other action" }).focus();
  fireEvent.click(screen.getByRole("button", { name: "Log reading" }));
  await screen.findByRole("dialog");
  await closeDialog(name);
  await waitFor(() => expect(document.activeElement).toBe(trigger.current));
});

it.each(["trigger", "captured", "heading"])("detachedExplicitTargetUsesCapturedOpenerThenHeading: %s", async (remaining) => {
  const explicit = createRef<HTMLButtonElement>();
  const opener = createRef<HTMLButtonElement>();
  const heading = createRef<HTMLHeadingElement>();
  function Fixture() {
    const [open, setOpen] = useState(false);
    const [launched, setLaunched] = useState(false);
    const launch = () => { setLaunched(true); setOpen(true); };
    return <>
      <h1 ref={heading} tabIndex={-1}>Readings</h1>
      {!launched && <button ref={explicit}>Original action</button>}
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={explicit} fallbackFocusRef={heading}>
        {remaining === "trigger"
          ? <DialogTrigger ref={opener} onClick={() => setLaunched(true)}>Open</DialogTrigger>
          : (remaining === "captured" || !launched) && <button ref={opener} onClick={launch}>Open</button>}
        <Content />
      </Dialog>
    </>;
  }
  render(<Fixture />);
  opener.current!.focus();
  fireEvent.click(opener.current!);
  await screen.findByRole("dialog");
  // Remove the explicit target through React, so no stale ref disguises the fallback.
  expect(explicit.current).toBeNull();
  const target = remaining === "heading" ? heading.current : opener.current;
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(target));
});

it.each(["hidden", "inert", "disabled", "display", "visibility", "fieldset"])("hiddenDisabledOrInertTargetUsesHeading: %s", async (unusable) => {
  const launcher = createRef<HTMLButtonElement>();
  const heading = createRef<HTMLHeadingElement>();
  function Fixture() {
    const [open, setOpen] = useState(false);
    const [invalid, setInvalid] = useState(false);
    return <>
      <h1 ref={heading} tabIndex={-1}>Readings</h1>
      <fieldset disabled={invalid && unusable === "fieldset"}
        hidden={invalid && unusable === "hidden"} inert={invalid && unusable === "inert"}
        style={{ display: invalid && unusable === "display" ? "none" : undefined,
          visibility: invalid && unusable === "visibility" ? "hidden" : undefined }}>
        <button ref={launcher} disabled={invalid && unusable === "disabled"}
          onClick={() => setOpen(true)}>Quick add</button>
      </fieldset>
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={launcher} fallbackFocusRef={heading}>
        <Content><button onClick={() => setInvalid(true)}>Remove launcher availability</button></Content>
      </Dialog>
    </>;
  }
  render(<Fixture />);
  launcher.current!.focus();
  fireEvent.click(launcher.current!);
  fireEvent.click(await screen.findByRole("button", { name: "Remove launcher availability" }));
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(heading.current));
});

it("nestedPortalReturnsInsideParentBeforeOriginalLauncher", async () => {
  const original = createRef<HTMLButtonElement>();
  const childLauncher = createRef<HTMLButtonElement>();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <button ref={original} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={original}>
        <Content>
          <Dialog>
            <DialogTrigger ref={childLauncher}>Show original</DialogTrigger>
            <DialogContent aria-describedby={undefined}>
              <DialogTitle>Original</DialogTitle><input aria-label="Original text" />
              <DialogClose>Back to record</DialogClose>
            </DialogContent>
          </Dialog>
        </Content>
      </Dialog>
    </>;
  }
  render(<Fixture />);
  fireEvent.click(original.current!);
  await screen.findByRole("dialog");
  childLauncher.current!.focus();
  fireEvent.click(childLauncher.current!);
  await screen.findByRole("dialog", { name: "Original" });
  const childReturns = vi.fn();
  const finalReturns = vi.fn();
  childLauncher.current!.addEventListener("focus", childReturns);
  original.current!.addEventListener("focus", finalReturns);
  fireEvent.click(screen.getByRole("button", { name: "Back to record" }));
  await waitFor(() => expect(document.activeElement).toBe(childLauncher.current));
  expect(childReturns).toHaveBeenCalledTimes(1);
  expect(finalReturns).not.toHaveBeenCalled();
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(original.current));
  expect(finalReturns).toHaveBeenCalledTimes(1);
});

it("preventedCloseAutofocusBelongsToTheNextDialog", async () => {
  const original = createRef<HTMLButtonElement>();
  const onClose = vi.fn();
  function Fixture() {
    const [first, setFirst] = useState(false);
    const [second, setSecond] = useState(false);
    return <>
      <button ref={original} onClick={() => setFirst(true)}>Quick add</button>
      <Dialog open={first} onOpenChange={setFirst} returnFocusRef={original}>
        <Content onCloseAutoFocus={e => { onClose(); e.preventDefault(); setSecond(true); }} />
      </Dialog>
      <Dialog open={second} onOpenChange={setSecond} returnFocusRef={original}>
        <DialogContent aria-describedby={undefined}>
          <DialogTitle>Add medication</DialogTitle><input aria-label="Medication" />
          <DialogClose>Done</DialogClose>
        </DialogContent>
      </Dialog>
    </>;
  }
  render(<Fixture />);
  fireEvent.click(original.current!);
  await screen.findByRole("dialog");
  const returns = vi.fn();
  original.current!.addEventListener("focus", returns);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Medication")));
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(returns).not.toHaveBeenCalled();
  await closeDialog("Done");
  await waitFor(() => expect(document.activeElement).toBe(original.current));
  expect(returns).toHaveBeenCalledTimes(1);
});

it("strictModeDoesNotRestoreTwiceOrOnInitialMount", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const returns = vi.fn();
  const closed = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <button ref={launcher} onFocus={returns} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={launcher}><Content onCloseAutoFocus={closed} /></Dialog>
    </>;
  }
  render(<StrictMode><Fixture /></StrictMode>);
  expect(returns).not.toHaveBeenCalled();
  expect(closed).not.toHaveBeenCalled();
  fireEvent.click(launcher.current!);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Value")));
  expect(returns).not.toHaveBeenCalled();
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(returns).toHaveBeenCalledTimes(1);
  expect(closed).toHaveBeenCalledTimes(1);
});

it("closeRefusalKeepsTheDialogFocused", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const onClose = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <button ref={launcher} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={next => { if (next) setOpen(next); }} returnFocusRef={launcher}>
        <Content onCloseAutoFocus={onClose} />
      </Dialog>
    </>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  const dialog = await screen.findByRole("dialog");
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  await act(async () => {});
  expect(dialog.contains(document.activeElement)).toBe(true);
  expect(onClose).not.toHaveBeenCalled();
});

it("scrollRestorationWithoutPreventionStillUsesDeclaredFallback", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const heading = createRef<HTMLHeadingElement>();
  const reader = createRef<HTMLDivElement>();
  const onClose = vi.fn(() => { reader.current!.scrollTop = 120; });
  function Fixture() {
    const [open, setOpen] = useState(false);
    const [launched, setLaunched] = useState(false);
    return <div ref={reader}>
      <h1 ref={heading} tabIndex={-1}>Readings</h1>
      {!launched && <button ref={launcher} onClick={() => { setLaunched(true); setOpen(true); }}>Quick add</button>}
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={launcher} fallbackFocusRef={heading}>
        <Content onCloseAutoFocus={onClose} />
      </Dialog>
    </div>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  const focused = vi.fn();
  heading.current!.addEventListener("focus", focused);
  const focus = vi.spyOn(heading.current!, "focus");
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(heading.current));
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(focused).toHaveBeenCalledTimes(1);
  expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  expect(reader.current!.scrollTop).toBe(120);
});

it.each(["content", "root", "scope"] as const)("return refs resolve Content before Root before scope: %s", async (level) => {
  const scope = createRef<HTMLButtonElement>();
  const root = createRef<HTMLButtonElement>();
  const content = createRef<HTMLButtonElement>();
  const returned = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <DialogFocusScope returnFocusRef={scope} onReturnFocus={returned}>
      <button ref={scope} onClick={() => setOpen(true)}>Quick add</button>
      <button ref={root}>Root action</button><button ref={content}>Content action</button>
      <Dialog open={open} onOpenChange={setOpen} returnFocusRef={level === "scope" ? undefined : root}>
        <Content returnFocusRef={level === "content" ? content : undefined} />
      </Dialog>
    </DialogFocusScope>;
  }
  render(<Fixture />);
  fireEvent.click(scope.current!);
  await screen.findByRole("dialog");
  await closeDialog();
  const target = { content, root, scope }[level].current;
  await waitFor(() => expect(document.activeElement).toBe(target));
  expect(returned).toHaveBeenCalledTimes(1);
});

it.each(["content", "root", "scope"] as const)("fallback refs resolve Content before Root before scope: %s", async (level) => {
  const scope = createRef<HTMLHeadingElement>();
  const root = createRef<HTMLHeadingElement>();
  const content = createRef<HTMLHeadingElement>();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <DialogFocusScope fallbackFocusRef={scope}>
      <h1 ref={scope} tabIndex={-1}>Scope heading</h1>
      <h2 ref={root} tabIndex={-1}>Root heading</h2><h2 ref={content} tabIndex={-1}>Content heading</h2>
      <button onClick={() => setOpen(true)}>Open</button>
      <Dialog open={open} onOpenChange={setOpen} fallbackFocusRef={level === "scope" ? undefined : root}>
        <Content fallbackFocusRef={level === "content" ? content : undefined} />
      </Dialog>
    </DialogFocusScope>;
  }
  render(<Fixture />);
  // fireEvent does not focus the button, so no captured opener masks fallback precedence.
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  await screen.findByRole("dialog");
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe({ content, root, scope }[level].current));
});

it("nested roots do not inherit or retire the outer launch scope", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const childLauncher = createRef<HTMLButtonElement>();
  const returned = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    const [child, setChild] = useState(false);
    return <DialogFocusScope returnFocusRef={launcher} onReturnFocus={returned}>
      <button ref={launcher} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={setOpen}>
        <Content>
          <button ref={childLauncher} onClick={() => setChild(true)}>Show evidence</button>
          <Dialog open={child} onOpenChange={setChild}>
            <DialogContent aria-describedby={undefined}>
              <DialogTitle>Evidence</DialogTitle><DialogClose>Back to record</DialogClose>
            </DialogContent>
          </Dialog>
        </Content>
      </Dialog>
    </DialogFocusScope>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  childLauncher.current!.focus();
  fireEvent.click(childLauncher.current!);
  await screen.findByRole("dialog", { name: "Evidence" });
  fireEvent.click(screen.getByRole("button", { name: "Back to record" }));
  await waitFor(() => expect(document.activeElement).toBe(childLauncher.current));
  expect(returned).not.toHaveBeenCalled();
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(returned).toHaveBeenCalledTimes(1);
});

it.each(["Keep editing", "Leave"])("sibling confirmation preserves the editor's focus ownership: %s", async (action) => {
  const launcher = createRef<HTMLButtonElement>();
  const cancel = createRef<HTMLButtonElement>();
  const returned = vi.fn();
  const launcherFocus = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    const [confirmLeave, setConfirmLeave] = useState(false);
    // AddMeasurementDialog renders these roots as siblings, not nested roots.
    return <DialogFocusScope returnFocusRef={launcher} onReturnFocus={returned}>
      <button ref={launcher} onFocus={launcherFocus} onClick={() => setOpen(true)}>Quick add</button>
      <Dialog open={open} onOpenChange={next => next ? setOpen(true) : setConfirmLeave(true)}>
        <DialogContent aria-describedby={undefined}>
          <DialogTitle>Record a measurement</DialogTitle><input aria-label="Value" />
          <button ref={cancel} onClick={() => setConfirmLeave(true)}>Cancel</button>
          <button onClick={() => setOpen(false)}>Save</button>
        </DialogContent>
      </Dialog>
      <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
        title="Leave this form?" description="This save hasn't been confirmed."
        cancelLabel="Keep editing" confirmLabel="Leave"
        onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </DialogFocusScope>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  for (let attempt = 0; attempt < (action === "Keep editing" ? 2 : 1); attempt++) {
    cancel.current!.focus();
    fireEvent.click(cancel.current!);
    await screen.findByRole("dialog", { name: "Leave this form?" });
    fireEvent.click(screen.getByRole("button", { name: action }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Leave this form?" })).toBeNull());
    if (action === "Keep editing") {
      await waitFor(() => expect(document.activeElement).toBe(cancel.current));
      expect(screen.getByRole("dialog", { name: "Record a measurement" })).toBeTruthy();
      expect(returned).not.toHaveBeenCalled();
      expect(launcherFocus).not.toHaveBeenCalled();
    }
  }
  if (action === "Keep editing") await closeDialog("Save");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(returned).toHaveBeenCalledTimes(1);
  expect(launcherFocus).toHaveBeenCalledTimes(1);
});

it.each(["sibling", "nested"])("a %s confirmation whose opener was locked returns to the editor, never the page", async (kind) => {
  const heading = createRef<HTMLHeadingElement>();
  function Fixture() {
    const [locked, setLocked] = useState(false);
    const [open, setOpen] = useState(true);
    return <DialogFocusScope fallbackFocusRef={heading}>
      <h1 ref={heading} tabIndex={-1}>Page</h1>
      <Dialog open>
        <DialogContent aria-describedby={undefined}>
          <DialogTitle>Record a measurement</DialogTitle>
          <button disabled={locked} onClick={() => setLocked(true)}>Save</button>
          {kind === "nested" && locked && <ConfirmDialog open={open} onOpenChange={setOpen} title="Leave this form?"
            cancelLabel="Keep editing" onConfirm={() => {}} />}
        </DialogContent>
      </Dialog>
      {kind === "sibling" && locked && <ConfirmDialog open={open} onOpenChange={setOpen} title="Leave this form?"
        cancelLabel="Keep editing" onConfirm={() => {}} />}
    </DialogFocusScope>;
  }
  render(<Fixture />);
  const editor = await screen.findByRole("dialog", { name: "Record a measurement" });
  const save = screen.getByRole("button", { name: "Save" });
  save.focus(); fireEvent.click(save);
  fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Leave this form?" })).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(editor));
});

it("StrictMode simultaneous sibling mounting preserves an acyclic return flow", async () => {
  const launcher = createRef<HTMLButtonElement>();
  const returned = vi.fn();
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <DialogFocusScope returnFocusRef={launcher} onReturnFocus={returned}>
      <button ref={launcher} onClick={() => setOpen(true)}>Quick add</button>
      {open && <>
        <Dialog open modal={false}><Content onInteractOutside={event => event.preventDefault()} /></Dialog>
        <Dialog open modal={false}>
          <DialogContent aria-describedby={undefined} onInteractOutside={event => event.preventDefault()}>
            <DialogTitle>Leave this form?</DialogTitle>
            <button onClick={() => setOpen(false)}>Leave both</button>
          </DialogContent>
        </Dialog>
      </>}
    </DialogFocusScope>;
  }
  render(<StrictMode><Fixture /></StrictMode>);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog", { name: "Leave this form?" });
  fireEvent.click(screen.getByRole("button", { name: "Leave both" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(returned).toHaveBeenCalledTimes(1);
});

it.each(["focus", "pointer"])("non-modal outside dismissal preserves the selected target: %s", async (interaction) => {
  const launcher = createRef<HTMLButtonElement>();
  const closed = vi.fn();
  const outside = vi.fn();
  const launcherFocus = vi.fn();
  render(<>
    <input aria-label="Outside note" />
    <Dialog modal={false} returnFocusRef={launcher}>
      <DialogTrigger ref={launcher} onFocus={launcherFocus}>Open</DialogTrigger>
      <Content onCloseAutoFocus={closed} onInteractOutside={outside} />
    </Dialog>
  </>);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  const input = screen.getByLabelText("Outside note");
  // Radix installs the document pointer listener after the opening click.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  if (interaction === "pointer") fireEvent.pointerDown(input, { button: 0 });
  act(() => input.focus());
  if (interaction === "pointer") {
    fireEvent.pointerUp(input, { button: 0 });
    fireEvent.click(input);
  }
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(closed).toHaveBeenCalledTimes(1));
  expect(document.activeElement).toBe(input);
  expect(outside).toHaveBeenCalled();
  expect(launcherFocus).not.toHaveBeenCalled();
});

it.each(["Escape", "Cancel"])("non-modal explicit dismissal still restores its launcher: %s", async (action) => {
  const launcher = createRef<HTMLButtonElement>();
  const outside = vi.fn((event: Event) => event.preventDefault());
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <button ref={launcher} onClick={() => setOpen(true)}>Open</button>
      <input aria-label="Outside note" />
      <Dialog modal={false} open={open} onOpenChange={setOpen} returnFocusRef={launcher}>
        <Content onInteractOutside={outside} />
      </Dialog>
    </>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  const dialog = await screen.findByRole("dialog");
  act(() => screen.getByLabelText("Outside note").focus());
  expect(outside).toHaveBeenCalledTimes(1);
  expect(dialog.isConnected).toBe(true);
  act(() => screen.getByLabelText("Value").focus());
  if (action === "Escape") fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  else fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
});

it.each([false, true])("replacement under the same owner cancels a deferred restore (prevented=%s)", async (prevented) => {
  const launcher = createRef<HTMLButtonElement>();
  const returned = vi.fn();
  const sourceFocus = vi.fn();
  const closed = vi.fn();
  function Fixture() {
    const [step, setStep] = useState(0);
    return <DialogFocusScope returnFocusRef={launcher} onReturnFocus={returned}>
      <button ref={launcher} onFocus={sourceFocus} onClick={() => setStep(1)}>Quick add</button>
      <Dialog open={step === 1} onOpenChange={() => setStep(0)}>
        <Content onCloseAutoFocus={e => { closed(); if (prevented) e.preventDefault(); }}>
          <button onClick={() => setStep(2)}>Continue</button>
        </Content>
      </Dialog>
      <Dialog open={step === 2} onOpenChange={() => setStep(0)}>
        <Content />
      </Dialog>
    </DialogFocusScope>;
  }
  render(<Fixture />);
  fireEvent.click(launcher.current!);
  await screen.findByRole("dialog");
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(closed).toHaveBeenCalledTimes(1));
  expect(document.activeElement).toBe(screen.getByLabelText("Value"));
  expect(sourceFocus).not.toHaveBeenCalled();
  expect(returned).not.toHaveBeenCalled();
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(launcher.current));
  expect(sourceFocus).toHaveBeenCalledTimes(1);
  expect(returned).toHaveBeenCalledTimes(1);
});

it("captures each new opener before caller autofocus and preserves forwarded content refs", async () => {
  const content = createRef<HTMLDivElement>();
  const value = createRef<HTMLInputElement>();
  const opened = vi.fn((event: Event) => { event.preventDefault(); value.current!.focus(); });
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <>
      <button onClick={() => setOpen(true)}>First opener</button>
      <button onClick={() => setOpen(true)}>Second opener</button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent ref={content} aria-describedby={undefined} onOpenAutoFocus={opened}>
          <DialogTitle>Record</DialogTitle><input aria-label="Note" ref={value} />
          <DialogClose>Cancel</DialogClose>
        </DialogContent>
      </Dialog>
    </>;
  }
  render(<Fixture />);
  for (const name of ["First opener", "Second opener"]) {
    const opener = screen.getByRole("button", { name });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole("dialog");
    expect(content.current).toBe(dialog);
    expect(document.activeElement).toBe(value.current);
    await closeDialog();
    await waitFor(() => expect(document.activeElement).toBe(opener));
  }
  expect(opened).toHaveBeenCalledTimes(2);
});

it("focusFirstAvailable skips invalid candidates and never focuses BODY or HTML", () => {
  render(<><div data-testid="plain" /><h1 tabIndex={-1}>Readings</h1><button disabled>Disabled</button></>);
  const bodyFocus = vi.spyOn(document.body, "focus");
  const htmlFocus = vi.spyOn(document.documentElement, "focus");
  const heading = screen.getByRole("heading");
  const detached = document.createElement("button");
  const plain = screen.getByTestId("plain");
  expect(focusFirstAvailable([document.body, document.documentElement, detached,
    screen.getByRole("button"), plain, heading])).toBe(heading);
  expect(document.activeElement).toBe(heading);
  expect(focusFirstAvailable([undefined, null, plain])).toBeNull();
  expect(document.activeElement).toBe(heading);
  expect(bodyFocus).not.toHaveBeenCalled();
  expect(htmlFocus).not.toHaveBeenCalled();
});

it("focusFirstAvailable verifies focus in the target's owner document", () => {
  const iframe = document.createElement("iframe");
  document.body.append(iframe);
  try {
    const other = iframe.contentDocument!;
    const target = other.createElement("button");
    other.body.append(target);
    expect(focusFirstAvailable([other.body, target])).toBe(target);
    expect(other.activeElement).toBe(target);
    expect(document.activeElement).toBe(iframe);
  } finally { iframe.remove(); }
});

it.each([false, true])("captures the opener before React child autoFocus (trigger=%s)", async (trigger) => {
  function Fixture() {
    const [open, setOpen] = useState(false);
    return <Dialog open={open} onOpenChange={setOpen}>
      {trigger ? <DialogTrigger>Open</DialogTrigger> : <button onClick={() => setOpen(true)}>Open</button>}
      <DialogContent aria-describedby={undefined}>
        <DialogTitle>Record</DialogTitle><input aria-label="Note" autoFocus />
        <DialogClose>Cancel</DialogClose>
      </DialogContent>
    </Dialog>;
  }
  render(<Fixture />);
  const opener = screen.getByRole("button", { name: "Open" });
  opener.focus();
  fireEvent.click(opener);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Note")));
  await closeDialog();
  await waitFor(() => expect(document.activeElement).toBe(opener));
});

// A grid's implicit column is `auto`, so a child whose min-content is wider than the dialog (a
// 24 px root font at 320 px) stretches the column past the dialog's edge, and the header's right
// padding no longer clears the absolutely placed Close button. The column must be minmax(0, 1fr).
// jsdom has no layout: the built-browser gate (accessibility-appearance.spec.ts, "target floors,
// long dialog title clearance…") measures it; this pins the class that fixes it.
it("sizes its single grid column to the dialog, never to its widest child", () => {
  render(<Dialog open><Content /></Dialog>);
  expect(screen.getByRole("dialog").className).toContain("grid-cols-[minmax(0,1fr)]");
});
