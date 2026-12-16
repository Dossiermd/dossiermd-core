import { type ReactNode, useEffect, useState } from "react";
import { cx } from "@/components/ui";

type Toast = { id: number; message: string; tone: "ok" | "error" };
let _id = 0;
const listeners = new Set<(t: Toast) => void>();

/** Fire a toast from anywhere (no context needed). */
export function toast(message: string, tone: "ok" | "error" = "ok") {
  const t = { id: ++_id, message, tone };
  for (const l of listeners) l(t);
}

export function ToastHost({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  useEffect(() => {
    const add = (t: Toast) => {
      setToasts((prev) => [...prev, t]);
      setTimeout(() => setToasts((prev) => prev.filter((x) => x.id !== t.id)), 4000);
    };
    listeners.add(add);
    return () => {
      listeners.delete(add);
    };
  }, []);
  return (
    <>
      {children}
      <div
        className="fixed bottom-4 right-4 z-[100] flex w-80 flex-col gap-2"
        role="status"
        aria-live="polite"
      >
        {toasts.map((t) => (
          <div
            key={t.id}
            role={t.tone === "error" ? "alert" : undefined}
            className={cx(
              "rounded-md border px-4 py-3 text-sm shadow-lg",
              t.tone === "error"
                ? "border-destructive/40 bg-destructive/10 text-destructive"
                : "border-success/40 bg-success/10 text-success",
            )}
          >
            {t.message}
          </div>
        ))}
      </div>
    </>
  );
}
