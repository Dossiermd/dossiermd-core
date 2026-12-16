/**
 * Fresh operator step-up for ONE privileged action. The canonical
 * `OperatorFactorPrompt` asks; the authenticator starts only from its accept click; the
 * one-use receipt lives only in this closure and is attached to exactly the mutation it was
 * minted for, then dropped (success or failure). Nothing is stored or retried on its own:
 * a refused receipt (403 `operator_step_up_required`) asks for a NEW assertion, and any
 * other failure is returned to the caller. A session boundary closes the prompt at once.
 */
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { OperatorFactorPrompt } from "@/components/OperatorFactorPrompt";
import {
  ApiError,
  api,
  assertOperatorPasskey,
  isStepUpRequired,
  type OperatorChallenge,
  type StepUpPurpose,
} from "@/lib/api";
import { BROWSER_BOUNDARY_EVENT } from "@/lib/browserSession";
import { OperatorFactorError } from "@/lib/operatorFactors";

interface Pending {
  purpose: StepUpPurpose;
  target: string;
  action: string;
  challenge: OperatorChallenge;
  mutate: (receipt: string) => Promise<unknown>;
  resolve: (value: unknown) => void;
  reject: (reason: unknown) => void;
  /** The action is out, so a cancel leaves the caller waiting for its own answer. */
  sending?: boolean;
}

export const STEP_UP_AGAIN = "That confirmation can't be used any more. Use your passkey again.";

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof OperatorFactorError
    ? err.message
    : "The passkey could not be checked. Try again.";
}

export function useOperatorStepUp(): {
  confirm: <T>(
    purpose: StepUpPurpose,
    target: string,
    action: string,
    mutate: (receipt: string) => Promise<T>,
  ) => Promise<T | undefined>;
  prompt: ReactNode;
} {
  const [pending, setPending] = useState<Pending | null>(null);
  const [asserting, setAsserting] = useState<Pending | null>(null);
  const busy = pending !== null && asserting === pending;
  const [error, setError] = useState<string | null>(null);
  const live = useRef<Pending | null>(null);
  live.current = pending;

  // An abandoned ceremony can still answer; it must never touch a newer one's prompt.
  function close(current: Pending) {
    if (live.current !== current) return;
    live.current = null;
    setPending(null);
  }

  useEffect(() => {
    // A session boundary (sign-out, another operator) drops the prompt and its proof now.
    const boundary = () => {
      const current = live.current;
      live.current = null;
      setPending(null);
      setError(null);
      current?.resolve(undefined);
    };
    window.addEventListener(BROWSER_BOUNDARY_EVENT, boundary);
    return () => window.removeEventListener(BROWSER_BOUNDARY_EVENT, boundary);
  }, []);

  const confirm = useCallback(
    <T,>(
      purpose: StepUpPurpose,
      target: string,
      action: string,
      mutate: (receipt: string) => Promise<T>,
    ) =>
      new Promise<T | undefined>((resolve, reject) => {
        setError(null);
        api.stepUpOptions(purpose, target).then(
          (challenge) =>
            setPending({
              purpose,
              target,
              action,
              challenge,
              mutate,
              resolve: resolve as (value: unknown) => void,
              reject,
            }),
          reject,
        );
      }),
    [],
  );

  function accept() {
    const current = live.current;
    if (!current || busy) return;
    setAsserting(current);
    setError(null);
    // Synchronous within the click: the authenticator starts inside the gesture.
    assertOperatorPasskey(current.challenge)
      .then((credential) => api.stepUpComplete(current.challenge, credential))
      .then(
        (receipt) => {
          // Cancelled: nothing goes out, however late the authenticator answers.
          if (live.current !== current) return;
          current.sending = true;
          return current.mutate(receipt).then(
            (result) => {
              close(current);
              current.resolve(result);
            },
            async (err) => {
              current.sending = false;
              if (!isStepUpRequired(err)) {
                close(current);
                current.reject(err);
                return;
              }
              if (live.current !== current) {
                current.resolve(undefined);
                return;
              }
              // The receipt was refused: a NEW assertion is needed; never a silent replay.
              try {
                const challenge = await api.stepUpOptions(current.purpose, current.target);
                if (live.current !== current) return;
                current.challenge = challenge;
                setError(STEP_UP_AGAIN);
              } catch (again) {
                close(current);
                current.reject(again);
              }
            },
          );
        },
        (err) => {
          if (live.current === current) setError(message(err));
        },
      )
      .finally(() => setAsserting((held) => (held === current ? null : held)));
  }

  function cancel() {
    const current = live.current;
    live.current = null;
    setPending(null);
    setError(null);
    if (!current?.sending) current?.resolve(undefined);
  }

  const prompt = pending ? (
    <OperatorFactorPrompt
      title="Confirm it's you"
      description={`Use your operator passkey to ${pending.action}. Your device will ask you to verify with a PIN, fingerprint or face.`}
      actionLabel="Use passkey"
      busy={busy}
      error={error}
      onAccept={accept}
      onCancel={cancel}
    />
  ) : null;
  return { confirm, prompt };
}

type ConfirmStepUp = ReturnType<typeof useOperatorStepUp>["confirm"];
const StepUpContext = createContext<ConfirmStepUp | null>(null);

/** One step-up prompt for the signed-in console; pages ask through `useStepUp`. */
export function OperatorStepUpProvider({ children }: { children: ReactNode }) {
  const { confirm, prompt } = useOperatorStepUp();
  return (
    <StepUpContext.Provider value={confirm}>
      {children}
      {prompt}
    </StepUpContext.Provider>
  );
}

export function useStepUp(): ConfirmStepUp {
  const confirm = useContext(StepUpContext);
  if (!confirm) throw new Error("useStepUp must be used within OperatorStepUpProvider");
  return confirm;
}
