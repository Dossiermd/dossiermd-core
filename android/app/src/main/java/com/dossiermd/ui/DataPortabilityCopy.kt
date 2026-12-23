package com.dossiermd.ui

// Twins: web/src/pages/DataExportPage.tsx ↔ iOS UI/DataPortabilityCopy.swift.
internal object DataPortabilityCopy {
    const val archiveAction = "Download my archive"
    const val backupAction = "Download encrypted backup"
    const val recovery = "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts."
    const val restoreRecovery = "You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself."
    const val supportWarning = "Do not send recovery phrases, archive passphrases or medical files in a support ticket."
    const val passphrase = "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered."
    const val offline = "The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file."
    const val unlockAction = "Save the unlock page"
    const val unlockReminder = "It needs the unlock page to open, so save that page too."
    fun archiveReady(isProtected: Boolean) =
        "Archive ready — choose where to save or share it." + if (isProtected) " $unlockReminder" else ""
    const val advancedTitle = "Advanced — JSON and FHIR"
    const val advancedIntro = "Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI."
    const val json = "JSON includes people, relationships, medical records and document metadata, without original file bytes."
    const val fhir = "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes."
    const val fhirLimit = "FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR."
}
