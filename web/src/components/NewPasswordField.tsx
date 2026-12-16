import { useLayoutEffect, useRef, type ChangeEventHandler } from "react";
import { Field } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { PASSWORD_HINT } from "@/lib/authMessages";

export function NewPasswordField({
  id, label, value, onChange, error, disabled, autoFocus,
}: {
  id: string;
  label: string;
  value: string;
  onChange: ChangeEventHandler<HTMLInputElement>;
  error?: string;
  disabled?: boolean;
  autoFocus?: boolean;
}) {
  const field = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const descriptionId = `${id}-${error ? "error" : "hint"}`;
  useLayoutEffect(() => {
    // Field owns the sole alert/hint paragraph; associate it without duplicating its copy
    // or changing the shared primitive used by the offline viewer.
    const description = field.current?.querySelector("p");
    if (description) description.id = descriptionId;
    if (error) input.current?.focus();
  }, [descriptionId, error]);
  return (
    <div ref={field}>
      <Field label={label} htmlFor={id} hint={PASSWORD_HINT} error={error}>
        <Input
          ref={input}
          id={id}
          type="password"
          autoComplete="new-password"
          required
          value={value}
          onChange={onChange}
          disabled={disabled}
          autoFocus={autoFocus}
          aria-invalid={!!error}
          aria-describedby={descriptionId}
        />
      </Field>
    </div>
  );
}
