// Written by scripts/adr-map-plugin.mjs from the record files in docs/adr/.
declare module "@generated/dossiermd-adr-map/default/adr-records.json" {
  export interface AdrRecord {
    /** "0004" */
    number: string;
    /** "0004-per-family-envelope-encryption", the file name and the URL under /adr/ */
    slug: string;
    /** The title without its "ADR-0004: " prefix. */
    title: string;
    /** The short sidebar label without its "0004: " prefix. */
    label: string;
    area: string;
    /** As written on the Status line, for example "Accepted" or "Superseded by ADR-0060". */
    status: string;
    supersededBy: string | null;
    /** YYYY-MM-DD */
    date: string;
    /** The other records this record's text links to, in number order. */
    links: string[];
  }
  const records: AdrRecord[];
  export default records;
}
