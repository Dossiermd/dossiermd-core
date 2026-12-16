import Foundation

// Wrong-PIN back-off for the PIN app-lock. PIN verification is trial decryption on the device,
// so nothing else limits guessing through the lock screen: after `pinFreeAttempts` wrong PINs
// in a row each further try waits, starting at `pinLockoutFirstSeconds` and doubling up to
// `pinLockoutMaxSeconds`. A six-digit PIN then takes years to sweep. The real or the duress PIN
// resets the count, so the count says nothing about which one was typed.
//
// Twin: Android data/PinAttempts.kt (same constants, schedule and copy).
let pinFreeAttempts = 5
let pinLockoutFirstSeconds: Int64 = 30
let pinLockoutMaxSeconds: Int64 = 3600

/// Seconds to wait after `failures` consecutive wrong PINs.
func pinLockoutSeconds(_ failures: Int) -> Int64 {
    if failures < pinFreeAttempts { return 0 }
    let doublings = min(failures - pinFreeAttempts, 20)
    return min(pinLockoutFirstSeconds << Int64(doublings), pinLockoutMaxSeconds)
}

/// The lock screen's message while a wait runs; minutes round up.
func pinWaitMessage(_ seconds: Int64) -> String {
    if seconds < 60 { return "Too many incorrect PINs. Try again in \(seconds) seconds." }
    let minutes = (seconds + 59) / 60
    return "Too many incorrect PINs. Try again in \(minutes) minute\(minutes == 1 ? "" : "s")."
}

/// The count and the wait's end. Not secret, so UserDefaults; a new PIN resets it.
struct PinAttemptStore {
    var defaults: UserDefaults = .standard
    private let failuresKey = "dm_pin_attempt_failures"
    private let untilKey = "dm_pin_attempt_until_ms"

    /// Seconds still to wait at `nowMs`, 0 when a PIN may be tried.
    func waitSeconds(nowMs: Int64) -> Int64 {
        let until = Int64(defaults.double(forKey: untilKey))
        return until > nowMs ? (until - nowMs + 999) / 1000 : 0
    }

    /// Record one wrong PIN at `nowMs`; returns the wait it starts (0 while attempts are free).
    @discardableResult
    func recordFailure(nowMs: Int64) -> Int64 {
        let failures = defaults.integer(forKey: failuresKey) + 1
        let wait = pinLockoutSeconds(failures)
        defaults.set(failures, forKey: failuresKey)
        defaults.set(Double(nowMs + wait * 1000), forKey: untilKey)
        return wait
    }

    func reset() {
        defaults.removeObject(forKey: failuresKey)
        defaults.removeObject(forKey: untilKey)
    }
}

func pinNowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
