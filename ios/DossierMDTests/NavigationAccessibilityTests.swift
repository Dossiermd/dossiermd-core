import XCTest
@testable import DossierMD

// The inputs behind the shell's ONE selected destination and the native target
// floor. Twin: Android ShellNavigationTest/ThemeSurfaceTest (`Space.hitTarget` = 48 dp); web
// AppShell.test NavRow `aria-current`. The rendered traits and real frames are checked by
// DossierMDUITests/FocusNavigationAccessibilityTests.
final class NavigationAccessibilityTests: XCTestCase {
    func testEachRouteSelectsTheOneBottomBarItemThatOwnsIt() {
        XCTAssertEqual(bottomBarSelection("me"), .home)
        XCTAssertEqual(bottomBarSelection("people"), .family)
        XCTAssertEqual(bottomBarSelection("calendar"), .schedule)
        XCTAssertEqual(bottomBarSelection("person/mem-1"), .me)
    }

    func testNestedRoutesReflectTheirOwningItem() {
        XCTAssertEqual(bottomBarSelection("calendar/evt-1?member=mem-1"), .schedule)
        XCTAssertEqual(bottomBarSelection("person/mem-1/reading"), .me)
        XCTAssertEqual(bottomBarSelection("me?panel=today"), .home)
    }

    func testRoutesOutsideTheBarSelectNothing() {
        for route in ["nutrition/mem-1", "measurements/mem-1", "exercise/strength", "settings", "help"] {
            XCTAssertNil(bottomBarSelection(route), route)
        }
        XCTAssertNil(bottomBarSelection(nil))
    }

    func testAddIsNeverASelectableDestination() {
        XCTAssertEqual(Set(BottomBarItem.allCases.map(\.rawValue)), ["home", "family", "schedule", "me"])
    }

    func testTheSidebarSelectsThroughTheSameOwner() {
        // The iPad List selection stores `navigationOwnerRoute`, so nested routes keep their item.
        XCTAssertEqual(navigationOwnerRoute("exercise/strength"), "exercise/strength")
        XCTAssertEqual(navigationOwnerRoute("calendar/evt-1?member=mem-1"), "calendar")
        XCTAssertTrue(Dest.Calendar.ownsRoute("calendar/evt-1"))
        XCTAssertTrue(Dest.ExerciseHub.ownsRoute("exercise/cardio"))
        XCTAssertFalse(Dest.Calendar.ownsRoute("calendarish"))
    }

    func testTheNativeTargetFloorIs44Points() {
        // "native uses 48 dp/44 pt" — both dimensions, on BottomItem, Menu, Add, Earlier,
        // dose removal and the dose sheet's "Add a new …" links.
        XCTAssertEqual(ACCESSIBLE_TARGET_PT, 44)
    }
}
