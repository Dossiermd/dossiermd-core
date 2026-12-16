/**
 * Re-export shim. The canonical primitive now lives in shared/ (@dossiermd/shared),
 * shared by web/, admin/ and the marketing site. This file preserves the @/components/ui/table import
 * path used across web. Edit the primitive in shared/src/ui/table.tsx.
 */
export * from "@dossiermd/shared/ui/table";
