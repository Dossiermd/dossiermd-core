// Top-level build file where you can add configuration options common to all sub-projects/modules.
plugins {
    alias(libs.plugins.about.libraries) apply false
    alias(libs.plugins.android.application) apply false
    // Golden-image screenshot tests; applied by :wear only.
    alias(libs.plugins.roborazzi) apply false
    alias(libs.plugins.test.retry) apply false
}

// Robolectric's android-all runtimes, for :app and :wear unit tests (which run Robolectric
// OFFLINE against build/robolectric-jars). Robolectric's own fetcher pulled ~150-200 MB per SDK
// from Maven Central at test time, outside the Gradle cache, and Maven Central rate-limited our
// shared LAN IP with HTTP 429. Gradle resolves them instead (from Google's Maven Central
// mirror, settings.gradle.kts) and caches them; the SHA-256 pins below are Maven Central's own
// bytes (its published .sha1 matched), so the mirror cannot swap them. The SDKs are the ones the
// tests run on: 36 = targetSdk, 35 and 32 via @Config. Bump with `robolectric` in the catalog.
// One configuration per SDK: they are one module, and a shared configuration keeps only the highest.
val robolectricRuntimes = listOf(
    libs.robolectric.android.all.api32,
    libs.robolectric.android.all.api35,
    libs.robolectric.android.all.api36,
).mapIndexed { index, runtime ->
    configurations.create("robolectricRuntime$index") { isTransitive = false }.also {
        dependencies.add(it.name, runtime)
    }
}
val robolectricSha256 = mapOf(
    "android-all-instrumented-12.1-robolectric-8229987-i7.jar" to
        "4bcf8fde62de31d0c6d6b98bd667abc9da526d46848d31284b5238ca6192c3ca",
    "android-all-instrumented-15-robolectric-14663667-2-i7.jar" to
        "725bfeef52877008fda3ee2ab764577f50d4195ac8954ee54b937f1266bf48bb",
    "android-all-instrumented-16-robolectric-13921718-2-i7.jar" to
        "1dbb8f78966631f0483b7e625f279c3b33931de573660645fb2c41d130732a9b",
)
tasks.register<Sync>("robolectricJars") {
    from(robolectricRuntimes)
    into(layout.buildDirectory.dir("robolectric-jars"))
    val expected = robolectricSha256
    inputs.property("sha256", expected)
    doLast {
        val found = destinationDir.listFiles().orEmpty().associate { file ->
            val digest = java.security.MessageDigest.getInstance("SHA-256")
            file.inputStream().use { input ->
                val buffer = ByteArray(1 shl 16)
                while (true) {
                    val read = input.read(buffer)
                    if (read < 0) break
                    digest.update(buffer, 0, read)
                }
            }
            file.name to digest.digest().joinToString("") { "%02x".format(it) }
        }
        check(found == expected) { "Robolectric runtimes do not match their pinned SHA-256: $found" }
    }
}
