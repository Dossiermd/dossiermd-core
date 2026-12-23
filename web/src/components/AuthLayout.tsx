import type { ReactNode } from "react";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";

/** Soft teal halo behind the hero (design backdrop); the setup page shares it. */
export function AuthHalo() {
  return (
    <div
      className="pointer-events-none absolute inset-x-0 top-0 h-[300px]"
      style={{
        background:
          "radial-gradient(120% 80% at 50% 0%, hsl(var(--accent)), transparent 70%)",
      }}
      aria-hidden="true"
    />
  );
}

export function AuthLayout({
  title,
  subtitle,
  children,
  footer,
  icon,
  brand,
}: {
  title: string;
  subtitle: string;
  children: ReactNode;
  footer?: ReactNode;
  /** Optional hero icon shown in a teal-tint tile instead of the brand mark (e.g. lock-reset). */
  icon?: ReactNode;
  /** Render the "DossierMD" wordmark as the heading instead of `title`. */
  brand?: boolean;
}) {
  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-auto bg-background p-6">
      <AuthHalo />
      <div className="relative flex w-[min(400px,100%)] flex-col gap-3.5">
        <div className="mb-1.5 text-center">
          {icon ? (
            <span className="mx-auto inline-grid size-[56px] place-items-center rounded-2xl bg-accent text-primary [&_svg]:size-7">
              {icon}
            </span>
          ) : (
            <BrandMark boxed size={60} className="mx-auto" />
          )}
          <h1 className="mt-4 font-serif text-[30px] font-semibold leading-none tracking-tight">
            {brand ? (
              <>
                Dossier<span className="text-primary">MD</span>
              </>
            ) : (
              title
            )}
          </h1>
          <p className="mt-2.5 text-[13px] font-medium text-muted-foreground">{subtitle}</p>
        </div>
        {children}
        {footer && <div className="text-center text-sm text-muted-foreground">{footer}</div>}
      </div>
    </div>
  );
}
