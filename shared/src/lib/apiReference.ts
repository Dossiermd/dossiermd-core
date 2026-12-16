/** Hosted docs are independent of API transport. Direct development needs both opt-ins. */
export function apiReferenceUrl(backendBase = "", developmentDocs = false): string {
  const hosted = "https://docs.dossiermd.com/reference/api/dossiermd-api";
  if (!developmentDocs || !/^https?:\/\/[^@/?#\\\s]+\/?$/.test(backendBase)) return hosted;
  try {
    const url = new URL(backendBase);
    if (url.username || url.password || url.pathname !== "/" || url.search || url.hash) return hosted;
    return `${url.origin}/api/v1/docs`;
  } catch { return hosted; }
}
