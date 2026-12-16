#!/bin/sh
set -eu
# Run at repository root inside a Swift toolchain container (see README.md). Full production files only.
swiftc ios/DossierMD/Data/CodableDefaults.swift ios/DossierMD/Data/ApiModelsClinical.swift \
  ios/DossierMD/Data/ExplanationJSON.swift ios/DossierMD/Data/RecordComparison.swift \
  ios/DossierMD/UI/CountryFormats.swift ios/DossierMD/UI/DateFormat.swift ios/DossierMD/UI/RecordExplanationPresentation.swift \
  ios/FoundationRecordExplanationTests/GuidedChecks.swift ios/FoundationRecordExplanationTests/main.swift \
  -o /tmp/dossiermd-record-explanation-foundation
/tmp/dossiermd-record-explanation-foundation
