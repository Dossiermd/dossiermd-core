/** Inline form error message — shared by Login / Register / Accept-invite so the
 *  styling and `role="alert"` (screen-reader announcement) never drift. */
export function FormError({ message }: { message?: string | null }) {
  if (!message) return null;
  return (
    <p className="text-sm text-destructive" role="alert">
      {message}
    </p>
  );
}
