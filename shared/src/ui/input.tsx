import { forwardRef, type InputHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { cn } from "../lib/cn";

// The shared, app-agnostic form controls (used by the Help Center search + the marketing
// site). Same base styling as web's web/src/components/ui/input.tsx, but WITHOUT the
// app-only <input type="date"> overlay (which depends on the app's timezone-aware
// formatDate). web keeps its richer copy; this one carries no app coupling.
const base =
  "flex min-h-[44px] min-w-[44px] w-full rounded-xl border border-input bg-card py-2 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  ({ className, type = "text", ...props }, ref) => (
    <input ref={ref} type={type} className={cn(base, "h-11 px-3.5", className)} {...props} />
  ),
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
