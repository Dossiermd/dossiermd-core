/**
 * The Tier lab's data: for each way a medical record can leave DossierMD, what happens to each
 * part of it, with or without "Keep private". Every cell was read from the code on main, and
 * every cite names the definition that enforces it. matrix.test.ts reads each cited file from
 * the repository and fails when a path or definition is missing, or the quoted text is no longer
 * in it.
 *
 * Two things in the code shape this file:
 * - A tier belongs to a field, not to a record. On a medical record the type, dates and
 *   hereditary marker are plaintext columns (Tier 0); the name, notes, code and details are
 *   ciphertext (Tier 1). The `Tier` enum in app/security/tiers.py names the classes; no code
 *   path checks it.
 * - Tier 2 is not a column. It is Tier 1 content on a row whose `exclude_from_processing`
 *   flag is true ("Keep private"). The flag filters whole rows, so a filtered path drops a
 *   private record's Tier 0 fields along with its content.
 */

/** Which part of the sample record the reader is looking at. */
export type Part = "meta" | "content";

/** The four states the two controls can produce. */
export type StateKey = "meta" | "metaPrivate" | "content" | "contentPrivate";

export const STATE_KEYS: readonly StateKey[] = ["meta", "metaPrivate", "content", "contentPrivate"];

export type Verdict = "carries" | "leaves" | "optIn";

export const VERDICT_LABEL: Record<Verdict, string> = {
  carries: "Carries it",
  leaves: "Leaves it out",
  optIn: "Only if opted in",
};

/** A pointer into the repository: `contains` must appear in the definition `symbol`, or in the
 *  file when there is none. The build looks its line up (docusaurus.config.ts, `citeLines`). */
export interface Cite {
  path: string;
  symbol?: string;
  contains: string;
}

export interface Cell {
  verdict: Verdict;
  reason: string;
}

export type GroupId = "copy" | "outward" | "processing";

export interface Exit {
  id: string;
  name: string;
  group: GroupId;
  /** Who or what starts it, and any switch it needs. */
  when: string;
  cells: Record<StateKey, Cell>;
  cites: Cite[];
}

export const GROUPS: readonly { id: GroupId; title: string; hint: string }[] = [
  {
    id: "copy",
    title: "Copies the family takes",
    hint: "The family's own copies. A full copy keeps private records, with their flag, so a restore or re-import loses nothing.",
  },
  {
    id: "outward",
    title: "Sent outside the family",
    hint: "Paths that hand data to someone else: a clinician, another family, a program, an outside assistant.",
  },
  {
    id: "processing",
    title: "Automated processing",
    hint: "Jobs inside the server that read decrypted data on the family's behalf.",
  },
];

export function stateKey(part: Part, isPrivate: boolean): StateKey {
  if (part === "meta") return isPrivate ? "metaPrivate" : "meta";
  return isPrivate ? "contentPrivate" : "content";
}

/** The tier of the selected part: Tier 0 fields stay Tier 0 on a private record. */
export function tierOf(part: Part, isPrivate: boolean): 0 | 1 | 2 {
  if (part === "meta") return 0;
  return isPrivate ? 2 : 1;
}

const REPO = "https://github.com/Dossiermd/dossiermd-core/blob/main/";

/** The cite's key in the `citeLines` map the build makes. */
export function citeKey(c: Cite): string {
  return `${c.path}#${c.symbol ?? ""}#${c.contains}`;
}

export function citeUrl(c: Cite, line: number): string {
  return `${REPO}${c.path}#L${line}`;
}

export function citeLabel(c: Cite, line: number): string {
  return `${c.path.split("/").pop() ?? c.path}:${line}`;
}

export function citeDescription(c: Cite, line: number): string {
  return `Source: ${c.path}, line ${line}, on GitHub`;
}

const all = (verdict: Verdict, reason: string): Cell => ({ verdict, reason });

export const EXITS: readonly Exit[] = [
  // ---------------------------------------------------------------- copies of record
  {
    id: "backup",
    name: "Encrypted backup",
    group: "copy",
    when: "An owner or admin downloads it, or the operator runs the backup command.",
    cells: {
      meta: all("carries", "The backup copies every row of the family. The type, dates and hereditary marker sit in its manifest as plaintext."),
      metaPrivate: all("carries", "The backup has no privacy filter. A private record's plaintext columns, the flag among them, are copied like any other row's."),
      content: all("carries", "Copied as the stored ciphertext and never decrypted. Reading it needs the family's recovery phrase."),
      contentPrivate: all("carries", "A restorable copy has to hold everything, so the private content travels too, still encrypted and still marked private."),
    },
    cites: [
      { path: "app/backup/archive.py", contains: "never opens the crypto boundary" },
      { path: "app/backup/archive.py", symbol: "_table_select", contains: "return select(model).where(model.family_id == family_id)" },
      { path: "app/api/data.py", symbol: "download_backup", contains: "Depends(require_family_admin)" },
    ],
  },
  {
    id: "archive",
    name: "Portable archive",
    group: "copy",
    when: "A person in the family downloads it from the Your data page, optionally behind a passphrase.",
    cells: {
      meta: all("carries", "The archive's record query has no privacy filter, and each record is written with its type and dates."),
      metaPrivate: all("carries", "Written out like any other record, with the flag kept as excluded_from_processing."),
      content: all("carries", "Decrypted into readable files. Anyone holding the file can read it, unless it was downloaded with a passphrase."),
      contentPrivate: all("carries", "Decrypted like any other record and marked private, so the choice survives a re-import."),
    },
    cites: [
      { path: "app/export/portable.py", symbol: "_collect", contains: "select(MedicalRecord)" },
      { path: "app/export/portable.py", symbol: "_collect", contains: '"excluded_from_processing": r.exclude_from_processing' },
      { path: "app/services/records.py", symbol: "import_record", contains: '"excluded_from_processing", data.get("exclude_from_processing", False)' },
    ],
  },
  {
    id: "export",
    name: "Readable export (JSON or FHIR)",
    group: "copy",
    when: "A person in the family downloads it.",
    cells: {
      meta: all("carries", "Every record of the family is exported, with its type and dates."),
      metaPrivate: all("carries", "The export reads every record. The JSON form keeps the flag; the FHIR form has no field for it."),
      content: all("carries", "Decrypted into the export."),
      contentPrivate: all("carries", "Decrypted and included. JSON marks it excluded_from_processing: true; FHIR carries it with no marker."),
    },
    cites: [
      { path: "app/export/exporter.py", symbol: "_collect", contains: "select(MedicalRecord).where(MedicalRecord.family_id == family_id)" },
      { path: "app/export/exporter.py", symbol: "_record_entry", contains: '"excluded_from_processing": r.exclude_from_processing' },
      { path: "app/export/fhir.py", symbol: "to_bundle", contains: 'data["records"]' },
    ],
  },
  {
    id: "moveout",
    name: "Move-out copy",
    group: "copy",
    when: "The person the record is about leaves for a family of their own and takes their records.",
    cells: {
      meta: all("carries", "Their records go into the new family through a portable archive built for that one person."),
      metaPrivate: all("carries", "The archive carries private records, and the import keeps their flag."),
      content: all("carries", "Decrypted in transit and encrypted again under the new family's key."),
      contentPrivate: all("carries", "Travels with them, re-encrypted under the new family's key and still marked private."),
    },
    cites: [
      { path: "app/services/moveout.py", symbol: "prepare_move_out", contains: "build_portable_archive(" },
      { path: "app/services/records.py", symbol: "import_record", contains: '"excluded_from_processing", data.get("exclude_from_processing", False)' },
    ],
  },
  // ---------------------------------------------------------------- outward
  {
    id: "report",
    name: "Doctor report link",
    group: "outward",
    when: "Someone in the family makes a report link for this person and includes the records section.",
    cells: {
      meta: all("carries", "Each record in the report shows its type and dates."),
      metaPrivate: all("leaves", "The report's query drops private rows before anything is read, so not even the type or date appears."),
      content: all("carries", "The name and notes are decrypted into the report."),
      contentPrivate: all("leaves", "The record query runs with the public-share filter, which excludes rows marked Keep private."),
    },
    cites: [
      { path: "app/services/report_share.py", symbol: "assemble_report", contains: "EgressPurpose.COPY_OF_RECORD if include_tier2 else EgressPurpose.PUBLIC_SHARE" },
      { path: "app/services/report_share.py", symbol: "assemble_report", contains: '_original_filter("medical_records"),' },
      { path: "app/services/private_egress.py", symbol: "_predicate", contains: "if purpose != EgressPurpose.COPY_OF_RECORD:" },
    ],
  },
  {
    id: "familyHistory",
    name: "Family history in a relative's report",
    group: "outward",
    when: "Someone makes a report for a blood relative of this person and includes the family-history section.",
    cells: {
      meta: all("carries", "The summary gives the inheritance pattern and dates, and leaves out the relative's name."),
      metaPrivate: all("leaves", "Private hereditary records are filtered out before the summary is built."),
      content: all("carries", "The condition's name is decrypted into the summary, without the name of the relative who has it."),
      contentPrivate: all("leaves", "The summary always uses the public-share filter, so a private condition is never read for a report, not even an emergency release."),
    },
    cites: [
      { path: "app/services/hereditary.py", symbol: "compute_hereditary_risk", contains: "else EgressPurpose.PUBLIC_SHARE" },
      { path: "app/services/report_share.py", symbol: "assemble_report", contains: "include_relative_names=False" },
    ],
  },
  {
    id: "breakglass",
    name: "Emergency release to a connected family",
    group: "outward",
    when: "An owner or admin sets up an emergency grant in advance. When the other family asks, the release waits out a period in which it can be refused.",
    cells: {
      meta: all("carries", "The release is a report, which lists each record's type and dates."),
      metaPrivate: all("optIn", "Left out unless the grant was set up to include private items. For a person with their own login, only that person can choose this."),
      content: all("carries", "The name and notes are decrypted into the released report."),
      contentPrivate: all("optIn", "Left out unless the grant explicitly includes private items. This is the one outward path that can carry them."),
    },
    cites: [
      { path: "app/models/breakglass.py", symbol: "BreakGlassGrant.include_private", contains: "include_private: Mapped[bool] = mapped_column(Boolean, default=False)" },
      { path: "app/services/breakglass.py", symbol: "resolve_request", contains: "include_tier2=grant.include_private" },
      { path: "app/services/report_share.py", symbol: "assemble_report", contains: 'if include_tier2 and section in {"records", "documents"}' },
      { path: "app/api/breakglass.py", symbol: "_private_needs_subject", contains: "member.user_id is not None and member.user_id != user_id" },
    ],
  },
  {
    id: "share",
    name: "Share with a connected family",
    group: "outward",
    when: "Someone in the family shares this record with a family they are connected to.",
    cells: {
      meta: all("carries", "The share copies the type, dates and hereditary marker into its encrypted payload."),
      metaPrivate: all("leaves", "Sharing a private record is refused, so nothing about it is sent."),
      content: all("carries", "Encrypted under a key made for this share, which the other family opens with its own key."),
      contentPrivate: all("leaves", "Refused with private_source. Marking a shared record private later revokes the share and removes the other family's copy of its key."),
    },
    cites: [
      { path: "app/services/sharing.py", symbol: "share_record", contains: "if record.exclude_from_processing:" },
      { path: "app/services/sharing.py", symbol: "_share_payload", contains: '"record_type": record.record_type.value' },
      { path: "app/services/records.py", symbol: "update_record", contains: "retire_source_egress(" },
      { path: "app/services/private_egress.py", symbol: "retire_source_egress", contains: "values(status=ShareStatus.revoked, cek_wrapped_recipient=None)" },
    ],
  },
  {
    id: "propagation",
    name: "Automatic sharing of hereditary conditions",
    group: "outward",
    when: "Runs by itself when a hereditary record is saved, if the family's sharing policy is on (the default) and a connected family holds a linked blood relative within its degree (first-degree by default).",
    cells: {
      meta: all("carries", "The automatic share carries the same type, dates and hereditary marker as a manual one."),
      metaPrivate: all("leaves", "A private record fails the eligibility check, so it is never shared and no relative is notified about it."),
      content: all("carries", "Sent as an ordinary encrypted share to each eligible family."),
      contentPrivate: all("leaves", "Never propagated."),
    },
    cites: [
      { path: "app/services/propagation.py", symbol: "_current_source", contains: "if not await sources_eligible(" },
      { path: "app/services/propagation.py", symbol: "notify_first_degree_relatives", contains: "current = await _current_source(session, record, actor_id)" },
      { path: "app/services/propagation.py", symbol: "propagate_record", contains: "current = await _current_source(session, record, shared_by_user_id)" },
      { path: "app/models/policy.py", symbol: "SharingPolicy.max_degree", contains: "max_degree: Mapped[int] = mapped_column(Integer, default=1)" },
    ],
  },
  {
    id: "publicApi",
    name: "Public API (personal access tokens)",
    group: "outward",
    when: "A person in the family creates a personal access token and a program reads /api/v1. The public_api flag is on by default.",
    cells: {
      meta: all("carries", "Records listed through the API include their type and dates."),
      metaPrivate: all("leaves", "Private records are filtered in SQL, before the limit and before anything is decrypted."),
      content: all("carries", "Decrypted and returned to the program holding the token."),
      contentPrivate: all("leaves", "Filtered out. The app itself still shows a person their own private records; the API does not."),
    },
    cites: [
      { path: "app/api/v1/records.py", symbol: "list_records", contains: "read_records_for_egress(" },
      { path: "app/services/records.py", symbol: "read_records_for_egress", contains: 'source_predicate("medical_records", family_id=family_id),' },
      { path: "app/services/feature_flags.py", symbol: "KNOWN_FLAGS", contains: '"public_api"' },
    ],
  },
  {
    id: "mcp",
    name: "Assistant connector (MCP)",
    group: "outward",
    when: "Off until an operator turns on the mcp_connector flag. Then a patient can connect an outside assistant, which reads on their instruction.",
    cells: {
      meta: all("carries", "Record lists the assistant reads include type and dates, and go to that assistant's provider."),
      metaPrivate: all("leaves", "Private rows are dropped in the query, before any count, search hit or decryption."),
      content: all("carries", "Decrypted and sent to the assistant the patient connected."),
      contentPrivate: all("leaves", "Filtered out in the same query."),
    },
    cites: [
      { path: "app/mcp_patient/reads.py", symbol: "_records", contains: "read_records_for_egress(" },
      { path: "app/services/records.py", symbol: "read_records_for_egress", contains: 'source_predicate("medical_records", family_id=family_id),' },
      { path: "app/services/feature_flags.py", symbol: "KNOWN_FLAGS", contains: '"mcp_connector"' },
    ],
  },
  // ---------------------------------------------------------------- processing
  {
    id: "index",
    name: "Search index for the assistant",
    group: "processing",
    when: "A background job indexes the family's records.",
    cells: {
      meta: all("carries", "The record type is written into the indexed text. The dates are not."),
      metaPrivate: all("leaves", "Private records are never indexed, so nothing about them enters the index."),
      content: all("carries", "Decrypted, embedded inside the deployment and stored again encrypted."),
      contentPrivate: all("leaves", "Never indexed. Marking a record private deletes its chunks in the same save, and a reindex purges any that remain."),
    },
    cites: [
      { path: "app/rag/indexer.py", symbol: "reindex_family", contains: "select(model.id, model.member_id).where(" },
      { path: "app/rag/indexer.py", symbol: "_record_text", contains: 'type_label = record.record_type.value.replace("_", " ")' },
      { path: "app/services/records.py", symbol: "update_record", contains: "delete(RecordChunk).where(RecordChunk.record_id == record.id)" },
      { path: "app/rag/indexer.py", symbol: "reindex_family", contains: "Purge chunks whose parent is now Tier-2" },
    ],
  },
  {
    id: "assistant",
    name: "Assistant chat",
    group: "processing",
    when: "Someone in the family asks the assistant a question. The model runs inside the deployment unless an operator allows an outside provider.",
    cells: {
      meta: all("carries", "Excerpts given to the model include the record type from the indexed text."),
      metaPrivate: all("leaves", "Retrieval checks the flag again on every question, so even a leftover chunk of a private record is never returned."),
      content: all("carries", "Matching excerpts are decrypted and sent to the chat model with the question."),
      contentPrivate: all("leaves", "Never retrieved, so it never reaches a model, inside the deployment or outside it."),
    },
    cites: [
      { path: "app/rag/retrieval.py", symbol: "retrieve_prepared", contains: 'source_predicate("medical_records", family_id=family_id),' },
      { path: "app/config.py", symbol: "Settings.ai_external_enabled", contains: "ai_external_enabled: bool = False" },
    ],
  },
];

/** What whoever runs the server can read. Not an exit: the honest limit under all of them. */
export const OPERATOR: { cells: Record<StateKey, string>; cites: Cite[] } = {
  cells: {
    meta: "Plaintext in the database. Anyone with database access reads it directly, no key needed.",
    metaPrivate: "Plaintext, private or not. The flag is plaintext too, so the operator can see that a record is private, though not what it says.",
    content: "Encrypted. In a family created under DM_TNO_MODE=enforce the server stores no key: the operator can read it only while one is in reach, during a member's request, a token in use, a worker job up to 30 minutes old, or with the recovery escrow. The export command runs there only with the family's recovery phrase. In an older family under compat, the server holds the key and the export command decrypts it.",
    contentPrivate: "In a family created under enforce, Keep private uses a second key that a member's device sends only when a request needs it; tokens, the escrow and worker jobs other than an export never hold it. In an older family under compat, it falls back to the family key and hides nothing from the operator.",
  },
  cites: [
    { path: "app/models/record.py", symbol: "MedicalRecord.exclude_from_processing", contains: "exclude_from_processing: Mapped[bool]" },
    { path: "app/security/envelope.py", symbol: "FamilyCipher._resolve_slot_key", contains: "if not self.strict_versioned:" },
    { path: "app/security/boundary.py", symbol: "_acquire_family_cipher", contains: "legacy KMS unwrap refused while DM_TNO_MODE=enforce" },
    { path: "app/security/grant_context.py", symbol: "_resolve_raw_bundle", contains: "if not ctx.grant_header:" },
    { path: "app/security/worker_ticket.py", symbol: "VAULT_TICKET_TTL_SECONDS", contains: "VAULT_TICKET_TTL_SECONDS = 1800" },
    { path: "app/security/worker_ticket.py", symbol: "seal_vault_ticket", contains: "allow_private is restricted to exports and key changes" },
    { path: "app/cli.py", symbol: "build_parser", contains: 'sub.add_parser("export"' },
  ],
};

/** The sample record the lab shows. Tier 0 fields are plaintext; the rest are ciphertext. */
export const SAMPLE = {
  person: "Mum",
  meta: [
    { label: "Type", value: "Condition" },
    { label: "Diagnosed", value: "2015" },
    { label: "Hereditary", value: "Yes" },
  ],
  content: [
    { label: "Name", value: "Type 2 diabetes" },
    { label: "Notes", value: "Found at a routine blood test." },
  ],
} as const;

export interface Tally {
  carries: number;
  leaves: number;
  optIn: number;
}

export function tally(key: StateKey): Tally {
  const t: Tally = { carries: 0, leaves: 0, optIn: 0 };
  for (const exit of EXITS) t[exit.cells[key].verdict] += 1;
  return t;
}

export const STATE_TITLE: Record<StateKey, string> = {
  meta: "Tier 0",
  metaPrivate: "Tier 0, private record",
  content: "Tier 1",
  contentPrivate: "Tier 2",
};

/** "4 of 13 ways out carry it, 1 only if opted in, 8 leave it out." */
export function countSentence(key: StateKey): string {
  const t = tally(key);
  const parts = [`${t.carries} of ${EXITS.length} ways out carry it`];
  if (t.optIn) parts.push(`${t.optIn} only if opted in`);
  parts.push(`${t.leaves} leave it out`);
  return `${parts.join(", ")}.`;
}

/** One sentence for the live region: the state, then the count. */
export function summarySentence(key: StateKey): string {
  return `${STATE_TITLE[key]}: ${countSentence(key)}`;
}
