import SwiftUI

/// Settings → Third-party licences: the repository NOTICE (DossierMD's licence, Required Notice and
/// the clinical and data notices, bundled from ../NOTICE by project.yml), then the notices for
/// third-party code in the app (Resources/OpenSourceLicences.txt). Twin of Android's
/// OpenSourceLicencesActivity.
struct OpenSourceLicencesScreen: View {
    let onDismiss: () -> Void

    private var text: String {
        guard let notice = Bundle.main.url(forResource: "NOTICE", withExtension: nil),
              let noticeBody = try? String(contentsOf: notice, encoding: .utf8),
              let url = Bundle.main.url(forResource: "OpenSourceLicences", withExtension: "txt"),
              let body = try? String(contentsOf: url, encoding: .utf8) else { return "Licence notices unavailable." }
        return noticeBody + "\n----------------------------------------\n\n" + body
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                Text(text)
                    .font(.footnote.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding()
            }
            .navigationTitle("Third-party licences")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done", action: onDismiss) } }
        }
    }
}
