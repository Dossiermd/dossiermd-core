import Foundation
import CoreLocation

// Port of android notify/GpsRecorderService.kt — the on-device GPS route recorder for cardio
// workouts (running / cycling / walking). Android used a foreground `Service` + the framework
// `LocationManager`; iOS uses `CLLocationManager` directly.
//
// PLATFORM DEVIATION — FOREGROUND ONLY. Android runs the recorder as a foreground Service with an
// ongoing notification, so it keeps streaming fixes with the app backgrounded. iOS declares **no**
// `UIBackgroundModes: location` (Info.plist "Background modes: none", matching the Android SSE
// foreground-only posture and avoiding the always-on-location App Store review burden), so this
// recorder is **foreground-only**: `requestWhenInUseAuthorization` (not Always) and location
// updates pause when the app is suspended. Recording an outdoor workout is an active, screen-on
// task, so this matches the real use; a true background recorder would need the Always
// authorization + the location background mode (deferred — tracked as an issue).
//
// PLATFORM DEVIATION — CLIENT-SIDE AUTO-PAUSE. The Kotlin recorder streams *every* fix and lets the
// backend compute moving-time / auto-pause "breaks" server-side (`app/services/exercise.py`
// `_route_summary`). Here we additionally drop obviously-stationary fixes (speed below
// [autoPauseSpeed]) so standing still doesn't pile up near-duplicate points; the server still
// derives the summary from the points, so this only thins them — it never changes the recorded
// route's shape. Manual pause (`RouteRecorder.pauseTo`) is honoured exactly as in the Kotlin.

/// Shared recording state the [GpsRecorderService] writes and the Exercise UI observes. There is
/// one active recording at a time. Points accumulate in [points]; the UI computes distance/time
/// from them (twin math in ExerciseScreen — `haversineM`/`routeDistanceM`/…), builds a
/// WorkoutSessionCreate with the route, and clears here. Nothing leaves the device except the
/// finished route the user chooses to save. (Android used Compose `mutableStateListOf`/
/// `mutableStateOf`; the SwiftUI twin is an `@MainActor` `ObservableObject` singleton.)
@MainActor
final class RouteRecorder: ObservableObject {
    static let shared = RouteRecorder()

    @Published var points: [RoutePoint] = []
    @Published private(set) var recording = false
    @Published private(set) var paused = false
    @Published private(set) var startedAtMs: Int64 = 0

    private init() {}

    func begin() {
        points.removeAll()
        startedAtMs = Int64(Date().timeIntervalSince1970 * 1000)
        recording = true
        paused = false
    }

    func addFix(_ loc: CLLocation) {
        guard recording, !paused else { return }
        points.append(
            RoutePoint(
                lat: loc.coordinate.latitude,
                lng: loc.coordinate.longitude,
                // Altitude is meaningful only when vertically fixed (verticalAccuracy >= 0),
                // the iOS analogue of Android's `Location.hasAltitude()`.
                ele: loc.verticalAccuracy >= 0 ? loc.altitude : nil,
                t: Date().timeIntervalSince1970
            )
        )
    }

    func pauseTo(_ p: Bool) {
        paused = p
    }

    func finish() {
        recording = false
        paused = false
    }

    func discard() {
        recording = false
        paused = false
        points.removeAll()
    }
}

/// Foreground-location recorder that streams GPS fixes into [RouteRecorder] while a run/ride is
/// recorded. Uses `CLLocationManager` (no third-party dependency — parity with the Android
/// framework `LocationManager`, which avoided Google Play Services). Mirrors the Kotlin companion
/// `start`/`stop`; call `RouteRecorder.shared.begin()` before `GpsRecorderService.start()` and
/// `RouteRecorder.shared.finish()`/`discard()` after `stop()`, exactly like the Android flow.
final class GpsRecorderService: NSObject, CLLocationManagerDelegate {
    static let shared = GpsRecorderService()

    /// Below this ground speed (m/s) a fix is treated as stationary and skipped — see the
    /// client-side auto-pause note at the top of this file. ~0.5 m/s ≈ a slow standstill.
    private static let autoPauseSpeed: CLLocationSpeed = 0.5

    private let manager = CLLocationManager()

    private override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
        // ~5 m minimum move between fixes: enough for a smooth track without draining the battery
        // (Android used a 2 s / 3 m cadence via requestLocationUpdates).
        manager.distanceFilter = 5
        manager.activityType = .fitness
    }

    private func startUpdates() {
        // Lazily request permission at the feature (ios/PORTING.md), when-in-use only.
        manager.requestWhenInUseAuthorization()
        manager.startUpdatingLocation()
    }

    private func stopUpdates() {
        manager.stopUpdatingLocation()
    }

    /// Begin streaming fixes into [RouteRecorder]. Companion-object parity with the Kotlin
    /// `GpsRecorderService.start(context)`.
    static func start() {
        shared.startUpdates()
    }

    /// Stop streaming fixes (parity with the Kotlin `GpsRecorderService.stop(context)`).
    static func stop() {
        shared.stopUpdates()
    }

    // MARK: CLLocationManagerDelegate

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        for loc in locations {
            // Quality gate: drop fixes with no/absurd horizontal fix.
            guard loc.horizontalAccuracy >= 0, loc.horizontalAccuracy < 100 else { continue }
            // Auto-pause: skip near-stationary fixes (see the top-of-file note). A negative
            // `speed` means "unknown", which we keep (don't auto-pause on missing speed).
            if loc.speed >= 0, loc.speed < Self.autoPauseSpeed { continue }
            Task { @MainActor in RouteRecorder.shared.addFix(loc) }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        // A transient failure (no fix yet, briefly denied) — the recorder stays in a no-fixes
        // state and the user can stop, mirroring the Kotlin SecurityException swallow.
    }
}
