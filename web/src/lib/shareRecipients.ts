// Remembered recipient emails for share links — people tend to share with the same finite
// set (a GP, a specialist, a family member), so we prefill suggestions for the next share.
// Stored locally (not PHI); most-recent first, capped.
// Swept at sign-out by LOCAL_PHI_KEYS in lib/api.ts: keep the two in step.
const KEY = "mm_share_recipients";
const MAX = 12;

export function getShareRecipients(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "[]");
    return Array.isArray(v) ? v.filter((x) => typeof x === "string") : [];
  } catch {
    return [];
  }
}

export function rememberShareRecipient(email: string): void {
  const e = email.trim();
  if (!e || !e.includes("@")) return;
  const next = [e, ...getShareRecipients().filter((x) => x.toLowerCase() !== e.toLowerCase())].slice(
    0,
    MAX,
  );
  localStorage.setItem(KEY, JSON.stringify(next));
}
