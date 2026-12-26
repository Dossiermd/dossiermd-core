import { Eye, EyeOff } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ChangeEventHandler } from "react";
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
  const [showPassword, setShowPassword] = useState(false);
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
        <div className="relative">
          <Input
            ref={input}
            id={id}
            type={showPassword ? "text" : "password"}
            autoComplete="new-password"
            required
            className="pr-10"
            value={value}
            onChange={onChange}
            disabled={disabled}
            autoFocus={autoFocus}
            aria-invalid={!!error}
            aria-describedby={descriptionId}
          />
          <button
            type="button"
            disabled={disabled}
            onClick={() => setShowPassword((v) => !v)}
            aria-label={showPassword ? "Hide password" : "Show password"}
            className="absolute inset-y-0 right-0 grid w-10 place-items-center text-muted-foreground hover:text-foreground disabled:opacity-50"
          >
            {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
          </button>
        </div>
      </Field>
    </div>
  );
}
