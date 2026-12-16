export const CONTEXT = "11111111-1111-4111-8111-111111111111";
export const SID = "22222222-2222-4222-8222-222222222222";
export function access(generation = 1, token = `access-${generation}`, sid = SID) {
  return { transport: "browser" as const, token_type: "bearer" as const, access_token: token,
    session_id: sid, refresh_generation: generation,
    session_expires_at: "2099-10-18T00:00:00Z", idle_expires_at: "2099-10-17T00:00:00Z" };
}
export const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json" },
});
export const refusal = (status = 401) => json({ detail: { code: "invalid", message: "Refused" } }, status);
export function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}
