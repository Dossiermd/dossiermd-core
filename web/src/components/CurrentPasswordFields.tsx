import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import type { Ref } from "react";

/** The shared confirmation fields for adding or removing account credentials. */
export function CurrentPasswordFields({
  id,
  password,
  onPasswordChange,
  twoFactorEnabled,
  code,
  onCodeChange,
  passwordRef,
  errorId,
  disabled = false,
}: {
  id: string;
  password: string;
  onPasswordChange: (value: string) => void;
  twoFactorEnabled: boolean;
  code: string;
  onCodeChange: (value: string) => void;
  passwordRef?: Ref<HTMLInputElement>;
  errorId?: string;
  disabled?: boolean;
}) {
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Confirm with your current password.</p>
      <Field label="Current password" htmlFor={`${id}-password`}>
        <Input
          id={`${id}-password`}
          ref={passwordRef}
          type="password"
          autoComplete="current-password"
          aria-describedby={errorId}
          aria-invalid={errorId ? true : undefined}
          required
          disabled={disabled}
          value={password}
          onChange={(e) => onPasswordChange(e.target.value)}
        />
      </Field>
      {twoFactorEnabled && (
        <Field label="Two-factor or recovery code" htmlFor={`${id}-code`}>
          <Input
            id={`${id}-code`}
            autoComplete="one-time-code"
            aria-describedby={`${id}-code-help`}
            required
            minLength={4}
            maxLength={64}
            disabled={disabled}
            value={code}
            onChange={(e) => onCodeChange(e.target.value)}
          />
          <p id={`${id}-code-help`} className="text-xs text-muted-foreground">
            Enter a code from your authenticator app or a recovery code.
          </p>
        </Field>
      )}
    </div>
  );
}
