import { forwardRef, useId, type InputHTMLAttributes, type ReactNode } from "react";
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
  /** Buttons on the field's own line, so a message below never pushes them away. */
  action?: ReactNode;
};

/** Twin: Android ui/DecimalField.kt ↔ iOS UI/DecimalField.swift. Domain validators own bounds.
 * The format hint always describes the field to a screen reader, and is drawn only under an entry
 * that can't be read as a number. */
export const DecimalInput = forwardRef<HTMLInputElement, DecimalInputProps>(
  ({ label, value, onChange, error, id, showHint = true, hintId, compact = false, action, ...props }, ref) => {
    const generatedId = useId();
    const fieldId = id ?? generatedId;
    const hint = showHint && error !== DECIMAL_HINT;
    const unreadable = value.trim() !== "" && parseNumber(value) === null;
    const errorId = `${fieldId}-error`;
    const ownHintId = `${fieldId}-hint`;
    // As in the native DecimalField twins, an identical local error already supplies the hint.
    const descriptions = [...new Set([
      ...(props["aria-describedby"]?.split(/\s+/) ?? []),
      !showHint && error !== DECIMAL_HINT ? hintId : undefined,
      error ? errorId : undefined,
      hint ? ownHintId : undefined,
    ].filter(Boolean))].join(" ") || undefined;
    const input = (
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
    );
    const content = (
      <>
        {action ? <div className="flex flex-wrap items-center gap-2">{input}{action}</div> : input}
        {error && <p id={errorId} className="text-xs text-destructive" role="alert">{error}</p>}
        {hint && <p id={ownHintId} hidden={!unreadable} className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>}
      </>
    );
    return compact ? <div>{content}</div> : <Field label={label} htmlFor={fieldId}>{content}</Field>;
  },
);
DecimalInput.displayName = "DecimalInput";
