/** Output encoding for generated markup.
 *
 *  `escapeMarkupText` escapes a value once for an XML/XHTML/HTML text node or a quoted
 *  attribute. Scalars XML 1.0 forbids (NUL and other C0 controls, lone surrogates,
 *  U+FFFE/U+FFFF) become U+FFFD so the document still parses, and CR becomes `&#13;` so a
 *  parser returns it instead of normalising it away. It is a text encoder, not a rich-HTML
 *  sanitiser: generated rich HTML still goes through DOMPurify. Never use it for URLs,
 *  JavaScript or CSS, or over text that is already markup.
 *
 *  TWIN: `app/services/output_encoding.py` `markup_text` — byte-identical output, pinned by
 *  the shared vectors in `tests/fixtures/output_encoding.json`. Pure and dependency-free:
 *  `viewer/scripts/assemble-fixture-archive.mjs` imports this file directly under Node. */

const REPLACEMENT = String.fromCharCode(0xfffd);

/** XML 1.0 Char: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF]. */
function isXmlChar(cp: number): boolean {
  return (
    cp === 0x9 ||
    cp === 0xa ||
    cp === 0xd ||
    (cp >= 0x20 && cp <= 0xd7ff) ||
    (cp >= 0xe000 && cp <= 0xfffd) ||
    (cp >= 0x10000 && cp <= 0x10ffff)
  );
}

const ENTITIES: Record<number, string> = {
  0x26: "&amp;",
  0x3c: "&lt;",
  0x3e: "&gt;",
  0x22: "&quot;",
  0x27: "&#x27;",
  0xd: "&#13;",
};

export function escapeMarkupText(value: string): string {
  let out = "";
  // for…of walks code points; a lone surrogate arrives as its own one-unit string.
  for (const ch of value) {
    const cp = ch.codePointAt(0) ?? 0;
    if (!isXmlChar(cp)) out += REPLACEMENT;
    else out += ENTITIES[cp] ?? ch;
  }
  return out;
}
