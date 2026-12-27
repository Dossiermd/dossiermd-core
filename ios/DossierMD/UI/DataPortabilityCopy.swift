// Twins: web/src/pages/DataExportPage.tsx ↔ Android ui/DataPortabilityCopy.kt.
enum DataPortabilityCopy {
    static let archiveTitle = "A copy that needs nothing from us"
    static let archiveIntro = "Your records, files and photos in one ZIP. Open it in any browser, with no internet and no DossierMD account."
    static let includedTitle = "What's included"
    static let includedViewer = "A viewer that works offline: charts, history, documents and your family tree."
    static let includedData = "Your records as readable JSON files, with a FHIR bundle for another health system."
    static let includedFiles = "Your original uploaded files, plus profile and meal photos."
    static let includedAccess = "Archive contents depend on your current access. Health-history questionnaires and private journals are included only when you can access them."
    static let plainAck = "This archive is not encrypted — I'll look after it."
    static let plainAckDetail = "It contains the readable health data you can access in this family, including relatives, leaving the app's protection. Anyone who opens the file can read it."
    static let protectedAck = "I'll keep the file and its passphrase safe."
    static let protectedAckDetail = "It contains the health data you can access in this family, including relatives. Anyone with the file and the passphrase can read it."
    static let archiveAction = "Download my archive"
    static let backupAction = "Download encrypted backup"
    static let backupTitle = "For safekeeping, not for reading"
    static let restoreTitle = "How restoring works"
    static let recovery = "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts."
    static let restoreRecovery = "You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself."
    static let supportWarning = "Do not send recovery phrases, archive passphrases or medical files in a support ticket."
    static let passphrase = "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered."
    static let unlockTitle = "Opening a protected archive"
    static let offline = "The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file."
    static let unlockAction = "Save the unlock page"
    static let unlockReminder = "It needs the unlock page to open, so save that page too."
    static func archiveReady(isProtected: Bool) -> String {
        "Archive ready — choose where to save or share it." + (isProtected ? " \(unlockReminder)" : "")
    }
    static let advancedTitle = "Advanced — JSON and FHIR"
    static let advancedIntro = "Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI."
    static let json = "JSON includes people, relationships, medical records and document metadata, without original file bytes."
    static let fhir = "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes."
    static let fhirLimit = "FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR."
}
