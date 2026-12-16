package com.dossiermd

/**
 * Diagnostic logging that exists ONLY in a debug build.
 *
 * The repo invariant is "never log secrets/PHI" (root `CLAUDE.md`, security invariants) and the
 * Android app was breaking it in release: `refreshMeasurements` printed the latest reading's
 * VALUE and `refreshWidget` printed the readiness SCORE and doses taken/target, at `Log.i`, where
 * adb, a shared bug report or a device-management agent can read them.
 *
 * The fix is a CHANNEL, not a per-argument audit. Classifying each interpolation as PHI or inert
 * is exactly the judgement that decays as logs get edited — `HealthConnectManager` had already
 * drifted into printing which record types a person has data for. So every diagnostic goes
 * through here and nothing is emitted unless [BuildConfig.DEBUG]. The lambda is what makes that
 * total: `inline` means a release build never even BUILDS the message string, so PHI is not
 * assembled into memory to be thrown away.
 *
 * Two things this deliberately is not:
 * - It is not an R8 `assumenosideeffects` rule. R8 is OFF in this app's release build
 *   (`optimization { enable = false }` in `build.gradle.kts`, and no `proguardFiles`), so such a
 *   rule would be inert while looking like protection.
 * - It is not a release-safe channel with a PHI filter. If a release diagnostic is ever genuinely
 *   needed it must be a separate, deliberately reviewed surface — not a `DevLog` someone widened.
 *
 * `scripts/check_kotlin_sources.py` enforces that this is the only file under a shipped source
 * tree (`src/main`, `src/release`, any future flavour) that may name `android.util.Log`, `print`,
 * `println`, `printStackTrace` or `System.out`. `src/debug` is exempt because it never ships.
 * `:wear` has no counterpart because the watch logs nothing and does not depend on `:app`; the
 * same guard holds it at zero.
 *
 * Precedent: `data/Network.kt` already does this for HTTP (`Level.BASIC` debug / `Level.NONE`
 * release). iOS needs no twin — `ios/DossierMD` contains no `print`/`NSLog`/`os_log` at all.
 */
object DevLog {
    inline fun d(tag: String, message: () -> String) {
        if (BuildConfig.DEBUG) android.util.Log.d(tag, message())
    }

    inline fun i(tag: String, message: () -> String) {
        if (BuildConfig.DEBUG) android.util.Log.i(tag, message())
    }

    inline fun w(tag: String, error: Throwable? = null, message: () -> String) {
        if (BuildConfig.DEBUG) android.util.Log.w(tag, message(), error)
    }
}
