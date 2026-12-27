import { forwardRef, useState, type InputHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { cn, formatClock, formatDate } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

// Horizontal padding is NOT in `base`: inputs/textarea use px-3.5, but a <select> needs
// pr-9 so its chevron (a background-image, see index.css) never overlaps the value text.
const base =
  "flex min-h-[44px] min-w-[44px] w-full rounded-xl border border-input bg-card py-2 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50";

// Twins: Android ui/Pickers.kt ↔ iOS UI/Pickers.swift; ISO callbacks, observable account format.
/**
 * A native date/time picker wearing a read-only face that renders its value in the account's
 * format. Native `type="date"`/`type="time"` controls always render in the BROWSER locale and
 * cannot be restyled, so without this one page can show `24/08/2026` in a dialog and
 * `08/24/2026` in a range picker, or `23:20` in one card and `10:00 PM` in the next.
 *
 * `Input` uses this for every controlled date/time field. It is exported for the compact call
 * sites (the shared range-picker pill) so they share the FORMATTING even though their chrome
 * differs — one implementation, two skins.
 */
export const FormattedDateInput = forwardRef<
  HTMLInputElement,
  InputHTMLAttributes<HTMLInputElement> & { faceClassName?: string }
>(({ className, faceClassName, type = "date", ...props }, ref) => {
  const context = useFormatPreferences();
  const [internal, setInternal] = useState(String(props.defaultValue ?? ""));
  const v = props.value === undefined ? internal : String(props.value ?? "");
  const { onClick, onChange, defaultValue: _defaultValue, ...rest } = props;
  const isDate = type === "date";
  const description = v ? (isDate ? formatDate(v, undefined, context) : formatClock(v, context)) : "";
  return (
    <div className={cn("relative flex min-h-[44px] min-w-[44px] items-center", className)}>
      <div
        aria-hidden
        className={cn("pointer-events-none flex items-center", faceClassName, !v && "text-muted-foreground")}
      >
        {description || (props.placeholder ?? (isDate ? "Pick a date" : "Pick a time"))}
      </div>
      <input
        ref={ref}
        type={type}
        className="absolute inset-0 size-full min-h-[44px] min-w-[44px] cursor-pointer opacity-0 disabled:cursor-not-allowed"
        // Browsers (Chrome/Edge/Firefox) only open the picker via the small indicator icon —
        // which our opacity-0 overlay hides — so a click on the field did nothing and the
        // picker looked broken. Open it explicitly. `showPicker()` is guarded: it throws
        // without transient user activation or on older browsers, in which case we fall back
        // to the native focus/keyboard behaviour.
        onClick={(e) => {
          onClick?.(e);
          try {
            e.currentTarget.showPicker?.();
          } catch {
            /* not user-activated / unsupported — leave native behaviour */
          }
        }}
        {...rest}
        value={v}
        aria-description={[props["aria-description"], description].filter(Boolean).join(" ") || undefined}
        onChange={event => {
          if (props.value === undefined) setInternal(event.currentTarget.value);
          onChange?.(event);
        }}
      />
    </div>
  );
});
FormattedDateInput.displayName = "FormattedDateInput";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  ({ className, type = "text", ...props }, ref) => {
    // Every date/time field shares the same observable account-format face.
    if (type === "date" || type === "time") {
      return (
        <FormattedDateInput
          ref={ref}
          type={type}
          className={cn("h-11", className)}
          faceClassName={cn(base, "h-11 px-3.5")}
          {...props}
        />
      );
    }
    return <input ref={ref} type={type} className={cn(base, "h-11 px-3.5", className)} {...props} />;
  },
);
Input.displayName = "Input";

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...props }, ref) => (
    <textarea ref={ref} className={cn(base, "min-h-20 px-3.5", className)} {...props} />
  ),
);
Textarea.displayName = "Textarea";

export const Select = forwardRef<
  HTMLSelectElement,
  React.SelectHTMLAttributes<HTMLSelectElement>
>(({ className, children, ...props }, ref) => (
  <select ref={ref} className={cn(base, "h-11 pl-3.5 pr-9", className)} {...props}>
    {children}
  </select>
));
Select.displayName = "Select";
