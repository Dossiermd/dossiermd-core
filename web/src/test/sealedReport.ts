// A device-sealed report as its recipient meets it: the envelope, the link that opens it and the
// metadata the server answers beside it.
import { frame, KDF_PARAMS, metaJson, passwordKeys, sealEnvelope } from "@/lib/outwardSeal";
import { b64uEncode, utf8Bytes } from "@/lib/tnoCrypto";

const K_LINK = new Uint8Array(32).fill(9);
const SALT = new Uint8Array(16).fill(3);

/** `password` seals the report under it too; the page then sends only `auth`, its proof. */
export async function sealedReport(report: { expires_at: string }, password: string | null = null) {
  const keys = password ? await passwordKeys(password, SALT) : null;
  const envelope = await sealEnvelope({
    purpose: "report",
    blobId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    plaintext: frame(
      metaJson({ asOf: "2026-11-01T12:00:00Z", contentType: "application/json", filename: null, subjectLabel: null }),
      utf8Bytes(JSON.stringify(report)),
    ),
    kLink: K_LINK,
    pwRoot: keys?.pwRoot ?? null,
  });
  return {
    path: `/report#token=tok_1&k=${b64uEncode(K_LINK)}`,
    auth: keys && b64uEncode(keys.auth),
    meta: {
      requires_password: keys !== null,
      expires_at: report.expires_at,
      needs_link_key: true,
      kdf: keys && { salt: b64uEncode(SALT), params: KDF_PARAMS },
    },
    response: () =>
      new Response(envelope.slice().buffer, { status: 200, headers: { "content-type": "application/octet-stream" } }),
  };
}
