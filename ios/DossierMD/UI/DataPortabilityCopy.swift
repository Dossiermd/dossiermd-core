// Twins: web/src/pages/DataExportPage.tsx ↔ Android ui/DataPortabilityCopy.kt.
enum DataPortabilityCopy {
    static let archiveAction = "Download my archive"
    static let backupAction = "Download encrypted backup"
    static let recovery = "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts."
    static let restoreRecovery = "You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself."
    static let supportWarning = "Do not send recovery phrases, archive passphrases or medical files in a support ticket."
    static let passphrase = "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered."
    static let offline = "Keep an unprotected ZIP in a secure location for direct offline viewing; the protected download cannot be opened directly in the offline viewer."
    static let advancedTitle = "Advanced — JSON and FHIR"
    static let advancedIntro = "Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI."
    static let json = "JSON includes people, relationships, medical records and document metadata, without original file bytes."
    static let fhir = "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes."
    static let fhirLimit = "FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR."
}
