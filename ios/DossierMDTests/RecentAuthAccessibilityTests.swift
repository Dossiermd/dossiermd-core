import XCTest
final class RecentAuthAccessibilityTests:XCTestCase {
    private func source(_ name:String)throws->String{try String(contentsOf:URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD/"+name),encoding:.utf8)}
    func testLabelsFocusAndScrolling()throws{
        let dialog=try source("Screens/RecentAuthDialog.swift")
        for label in ["Current password","Authenticator or recovery code","Confirm","Use a passkey","Cancel"]{XCTAssertTrue(dialog.contains(".accessibilityLabel(\""+label+"\")"),label)}
        for token in ["@AccessibilityFocusState",".accessibilityFocused","@FocusState","ScrollView","Show password","Hide password"]{XCTAssertTrue(dialog.contains(token),token)}
        XCTAssertFalse(dialog.contains(".dynamicTypeSize("));XCTAssertFalse(dialog.contains("frame(height:"))
    }
    func testAnnouncementsAndBothCapturedTriggers()throws{
        let controller=try source("UI/RecentAuth.swift")
        XCTAssertTrue(controller.contains("func announceRecentAuth(_ message:String){announce(message)}"))
        XCTAssertTrue(controller.contains("RECENT_AUTH_ACTION_CANCELLED"));XCTAssertTrue(controller.contains("RECENT_AUTH_REQUIRED"));XCTAssertTrue(controller.contains("RECENT_AUTH_CANCELLED"))
        for name in ["DataExportScreen.swift","BackgroundExports.swift"]{let text=try source("Screens/"+name);XCTAssertTrue(text.contains("recentAuth.run"));XCTAssertTrue(text.contains(".accessibilityFocused"));XCTAssertTrue(text.contains("returnFocus"))}
    }
}
