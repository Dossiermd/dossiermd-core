// The mechanical rules from STYLE.md, shared by check-prose.mjs (the pages) and
// build-api-spec.mjs (the text of the generated API reference).

// Public safety: commit hashes and hosted-service hostnames.
export const SAFETY_RULES = [
  [/\b[0-9a-f]{9,40}\b/, "looks like a git commit hash"],
  [/\bapp\.(?:eu|us)\.dossiermd\.com\b/, "hosted-service hostname"],
];

// Voice (STYLE.md "Words and patterns we do not use").
export const VOICE_RULES = [
  [/\b(?:delve|delves|delving|robust|seamless(?:ly)?|leverag(?:e|es|ed|ing)|utilis(?:e|es|ed|ing)|crucial|pivotal|cutting-edge|state-of-the-art|game-changer|empower(?:s|ed|ing)?|tapestry|testament|myriad|plethora|streamline[sd]?|battle-tested|world-class)\b/i, "banned word"],
  [/\b(?:simply|obviously|of course|basically)\b/i, "banned filler word"],
  [/\b(?:It's|It is) (?:worth noting|important to note)\b/i, "banned phrase"],
  [/^(?:In summary|In conclusion|To sum up|Overall|Ultimately),/i, "banned summary opener"],
  [/\bHere's (?:the thing|how)\b|\bLet's\b(?! Encrypt)|\bThe good news is\b/, "banned phrase"],
  [/!(?:\s|$)/, "exclamation mark"],
];
