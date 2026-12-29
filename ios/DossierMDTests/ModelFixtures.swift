@testable import DossierMD

extension Me {
    /// An account in no family. The app itself always has to say which families there are.
    init(id: String, email: String, display_name: String) {
        self.init(id: id, email: email, display_name: display_name, units: [])
    }
}
