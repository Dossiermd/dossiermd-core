import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { setSecretKeyPrompt } from "@/lib/opaqueAccount";

export const SECRET_KEY_PROMPT_TITLE = "Enter your Secret Key";
export const SECRET_KEY_PROMPT_DESCRIPTION =
  "Your account's Secret Key is needed with your password to confirm this. It is used on this device only and is not sent.";

/**
 * The ONE prompt for a Secret Key in the middle of a form. An account whose password is combined
 * with a Secret Key needs it for every proof of that password (`lib/opaqueAccount.ts`), so every
 * re-auth form gets this prompt rather than a field of its own. Mounted once at the app root; it
 * resolves with the typed key, or null when the person cancels (the form then sends nothing).
 */
export function SecretKeyPromptHost() {
  const pending = useRef<((value: string | null) => void) | null>(null);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");

  const settle = (answer: string | null) => {
    const resolve = pending.current;
    pending.current = null;
    setOpen(false);
    setValue("");
    resolve?.(answer);
  };

  useEffect(() => {
    setSecretKeyPrompt(() => new Promise<string | null>((resolve) => {
      // One question at a time: a second asker gets no key and sends nothing.
      if (pending.current) { resolve(null); return; }
      pending.current = resolve;
      setOpen(true);
    }));
    return () => {
      setSecretKeyPrompt(null);
      pending.current?.(null);
      pending.current = null;
    };
  }, []);

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) settle(null); }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{SECRET_KEY_PROMPT_TITLE}</DialogTitle>
          <DialogDescription>{SECRET_KEY_PROMPT_DESCRIPTION}</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) settle(value.trim());
          }}
        >
          <Field label="Secret Key" htmlFor="secret-key-prompt">
            <Input
              id="secret-key-prompt"
              type="text"
              autoComplete="off"
              spellCheck={false}
              placeholder="DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX"
              className="font-mono text-xs uppercase"
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => settle(null)}>Cancel</Button>
            <Button type="submit" disabled={!value.trim()}>Confirm</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
