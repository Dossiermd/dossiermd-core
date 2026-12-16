import { forwardRef, useId, type InputHTMLAttributes } from "react";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DECIMAL_HINT, parseNumber } from "@/lib/utils";

type DecimalInputProps = Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "type" | "inputMode" | "value" | "defaultValue" | "onChange" | "min" | "max" | "step"
> & {
  label: string;
  value: string;
  onChange: (raw: string, parsed: number | null) => void;
  error?: string;
  showHint?: boolean;
  hintId?: string;
  compact?: boolean;
};

/** Twin: Android ui/DecimalField.kt ↔ iOS UI/DecimalField.swift. Domain validators own bounds. */
export const DecimalInput = forwardRef<HTMLInputElement, DecimalInputProps>(
  ({ label, value, onChange, error, id, showHint = true, hintId, compact = false, ...props }, ref) => {
    const generatedId = useId();
    const fieldId = id ?? generatedId;
    const message = error || (showHint ? DECIMAL_HINT : undefined);
    const descriptionId = `${fieldId}-description`;
    // As in the native DecimalField twins, an identical local error already supplies the hint.
    const descriptions = [...new Set([...(props["aria-describedby"]?.split(/\s+/) ?? []), !showHint && message !== DECIMAL_HINT ? hintId : undefined, message ? descriptionId : undefined].filter(Boolean))].join(" ") || undefined;
    const content = (
      <>
        <Input
          {...props}
          ref={ref}
          id={fieldId}
          aria-label={compact ? label : props["aria-label"]}
          type="text"
          inputMode="decimal"
          value={value}
          aria-describedby={descriptions}
          aria-invalid={error ? true : props["aria-invalid"]}
          onChange={(e) => {
            const raw = e.currentTarget.value;
            onChange(raw, parseNumber(raw));
          }}
        />
        {message && <p id={descriptionId} className={error ? "text-xs text-destructive" : "text-xs text-muted-foreground"} role={error ? "alert" : undefined}>{message}</p>}
      </>
    );
    return compact ? <div>{content}</div> : <Field label={label} htmlFor={fieldId}>{content}</Field>;
  },
);
DecimalInput.displayName = "DecimalInput";
