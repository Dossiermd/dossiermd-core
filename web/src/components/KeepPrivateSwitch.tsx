import { Switch } from "@/components/ui/switch";

/** The "Keep private" row of a form. TWIN: Android / iOS `ToggleRow` with a subtitle. */
export function KeepPrivateSwitch({ hint, checked, onCheckedChange, disabled }: {
  hint: string;
  checked: boolean;
  onCheckedChange: (keepPrivate: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <label className="flex items-start justify-between gap-3 text-sm">
      <span>
        <span className="font-medium text-ink-1">Keep private</span>
        <span className="mt-0.5 block text-xs text-muted-foreground">{hint}</span>
      </span>
      <Switch checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} aria-label="Keep private" />
    </label>
  );
}
