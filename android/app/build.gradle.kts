import java.net.URI
import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.about.libraries)
    // Compose compiler plugin. AGP 9.2.1 provides Kotlin built-in; if sync reports a
    // version mismatch, align `kotlin` in libs.versions.toml (see android/README.md).
    alias(libs.plugins.compose.compiler)
    // Golden-image screenshots of the redesigned screens. The goldens are checked in (see the
    // `roborazzi` block below) because they are the assertion, not build output. Same wiring as
    // :wear, which has verified the watch surfaces this way since the widget redesign.
    alias(libs.plugins.roborazzi)
    alias(libs.plugins.test.retry)
    // Code coverage for JVM unit tests (mirrors the backend pytest-cov / web vitest coverage).
    jacoco
}

// Pin JaCoCo to a release that supports JDK 21, which the Gradle daemon runs on.
jacoco { toolVersion = "0.8.12" }

// On CI, rerun a failed test once in the same build: a few load-sensitive tests can fail on a
// busy runner, and a whole-job rerun costs ~40 min. A test that
// fails twice still fails the build; one that passes on retry is reported as flaky in the job
// summary (scripts/report_junit_flakes.py). More than 25 failures is a real break: no retry.
// Local runs are unchanged.
tasks.withType<Test>().configureEach {
    extensions.configure<org.gradle.testretry.TestRetryTaskExtension> {
        if (System.getenv("CI") != null) {
            maxRetries.set(1)
            maxFailures.set(25)
            failOnPassedAfterRetry.set(false)
        }
    }
}

// CI splits the unit tests across parallel jobs (.github/workflows/android.yml): with
// -Pdm.testShard=2/5 a test task runs only the classes whose name hashes to shard 2 of 5, a nested
// class with its outer class. Without the property every class runs, as before.
providers.gradleProperty("dm.testShard").orNull?.let { shard ->
    val (index, count) = shard.split("/").map(String::toInt)
    require(index in 1..count) { "dm.testShard must be i/n with 1 <= i <= n, got $shard" }
    tasks.withType<Test>().configureEach {
        include { element ->
            element.isDirectory ||
                Math.floorMod(element.path.substringBefore('$').removeSuffix(".class").hashCode(), count) == index - 1
        }
    }
}

// API base URL, resolved per-machine so no code edit is needed to target a real
// device. Precedence: `mm.apiBaseUrl` in local.properties (gitignored) > the
// -Pmm.apiBaseUrl Gradle property > DM_ANDROID_API_BASE_URL > the emulator's host.
// A physical device should use its mesh-VPN service URL. Must end in "/".
val apiBaseUrl: String = run {
    val props = Properties()
    val f = rootProject.file("local.properties")
    if (f.exists()) f.inputStream().use { props.load(it) }
    (props.getProperty("mm.apiBaseUrl")
        ?: project.findProperty("mm.apiBaseUrl") as String?
        ?: System.getenv("DM_ANDROID_API_BASE_URL")
        ?: "http://10.0.2.2:7400/").let { if (it.endsWith("/")) it else "$it/" }
}

// Tester builds name the staging host (`mm.stagingHost` in local.properties, or -Pmm.stagingHost);
// it is not in source. Absent, the app offers no staging environment.
val stagingHost: String = run {
    val props = Properties()
    val f = rootProject.file("local.properties")
    if (f.exists()) f.inputStream().use { props.load(it) }
    (props.getProperty("mm.stagingHost") ?: project.findProperty("mm.stagingHost") as String? ?: "").trim()
}

// Release version wiring (a release build passes these from the vX.Y.Z tag):
// -Pmm.versionName / -Pmm.versionCode. Defaults keep local/dev builds unchanged.
val appVersionName: String = (project.findProperty("mm.versionName") as String?) ?: "1.0"
val appVersionCode: Int = (project.findProperty("mm.versionCode") as String?)?.toInt() ?: 1

// Release signing from the ENVIRONMENT (CI only — the release job decodes the
// keystore secret to a temp file and exports these). All four present => signed
// release; otherwise the release build stays unsigned and local builds are unaffected.
val releaseKeystoreFile: String? = System.getenv("ANDROID_KEYSTORE_FILE")
val releaseKeystorePassword: String? = System.getenv("ANDROID_KEYSTORE_PASSWORD")
val releaseKeyAlias: String? = System.getenv("ANDROID_KEY_ALIAS")
val releaseKeyPassword: String? = System.getenv("ANDROID_KEY_PASSWORD")
val hasReleaseSigning =
    !releaseKeystoreFile.isNullOrBlank() && !releaseKeystorePassword.isNullOrBlank() &&
        !releaseKeyAlias.isNullOrBlank() && !releaseKeyPassword.isNullOrBlank()

// Ship the resolved dependency notices and full SPDX texts in each APK, offline.
aboutLibraries {
    offlineMode.set(true)
    collect {
        includePlatform.set(false)
        configPath.set(rootProject.layout.projectDirectory.dir("licences/config"))
    }
    // requireLicense reports declarations; verify.gradle enforces declaration/full-text failures.
    library { requireLicense.set(true) }
}
apply(from = rootProject.file("licences/verify.gradle"))

android {
    sourceSets.getByName("main").kotlin.directories.add("../licences/src/main/java")
    sourceSets.getByName("test").resources.srcDir("../../tests/fixtures")
    namespace = "com.dossiermd"
    compileSdk {
        version = release(37)
    }

    defaultConfig {
        applicationId = "com.dossiermd"
        minSdk = 26
        targetSdk = 36
        versionCode = appVersionCode
        versionName = appVersionName

        testInstrumentationRunner = "com.dossiermd.DossierMDTestRunner"

        // Base URL of the DossierMD API (see `apiBaseUrl` above for how it's resolved).
        buildConfigField("String", "API_BASE_URL", "\"$apiBaseUrl\"")
        buildConfigField("String", "STAGING_HOST", "\"$stagingHost\"")
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(releaseKeystoreFile!!)
                storePassword = releaseKeystorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }
    buildTypes {
        debug {
            // Produce JaCoCo exec data from `testDebugUnitTest`; AGP then auto-generates the
            // `createDebugUnitTestCoverageReport` task (HTML + XML under build/reports/coverage).
            enableUnitTestCoverage = true
        }
        release {
            // R8: ships only the code and resources the app reaches. A mistake in the rules shows only at run time.
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }
    testOptions {
        unitTests {
            // Return defaults (0/null) for un-mocked android.* stubs instead of throwing, so a
            // pure twin function that transitively touches an Android type still runs on the JVM.
            isReturnDefaultValues = true
            // Robolectric reads the merged manifest and this module's resources. Without it the
            // screenshot suite sees neither — which for these screens means no theme, no bundled
            // Hanken Grotesk and no Newsreader, so every golden would be typeset in the platform
            // fallback and prove nothing about the design.
            isIncludeAndroidResources = true
            all {
                // Robolectric on JDK 17+ reflects into these to build its Android runtime.
                // Straight from robolectric.org's getting-started; without them the sandbox
                // fails to initialise with InaccessibleObjectException.
                it.jvmArgs(
                    "--add-opens=java.base/java.lang=ALL-UNNAMED",
                    "--add-opens=java.base/java.util=ALL-UNNAMED",
                    "--add-opens=java.base/java.io=ALL-UNNAMED",
                    "--add-opens=java.base/java.net=ALL-UNNAMED",
                    "--add-opens=java.base/java.security=ALL-UNNAMED",
                    "--add-opens=java.base/java.text=ALL-UNNAMED",
                    "--add-opens=java.base/jdk.internal.access=ALL-UNNAMED",
                    "--add-opens=java.desktop/java.awt.font=ALL-UNNAMED",
                )
                // Native-graphics rasterisation of a 412x892 phone screen, times the light, dark
                // and high-contrast passes over every archetype.
                // Parallel test JVMs, opt-in: CI sets DM_TEST_FORKS from the ANDROID_TEST_FORKS repository
                // variable (default 1, so a developer's run is exactly as before). The suite is ~6,600 tests
                // in ~650 classes, ~84 min in ONE JVM, with no long tail (the slowest class is ~5 min), so
                // forks scale close to linearly. A fork's live heap stays under ~0.7 GB and its committed
                // heap peaked at 2.7 GB, so every test JVM is capped at 3 GB, forked or not: four of them
                // plus the Gradle and Kotlin daemons and the Wear test JVM must fit the runner's memory.
                val forks = (System.getenv("DM_TEST_FORKS")?.toIntOrNull() ?: 1).coerceAtLeast(1)
                it.maxHeapSize = "3g"
                it.maxParallelForks = forks
                // GC pauses of each test JVM, uploaded with a failed CI run: a 20 s Compose wait that runs
                // out is either a starved machine or a stalled JVM, and this tells which. One file PER JVM
                // (%p = its pid): forks opening one shared name race on the JVM's rotate-on-open rename.
                val gcLog = layout.buildDirectory.file("reports/gc/${it.name}-%p.log").get().asFile
                it.doFirst { gcLog.parentFile.mkdirs() }
                it.jvmArgs("-Xlog:gc:file=${gcLog.absolutePath}:time,uptime")
                // Goldens are pixel comparisons, so the JVM's default zone is an INPUT to them:
                // every frame that renders a clock through `displayZone()`/`fmtTime` was otherwise
                // recorded in whichever zone its author's machine happened to be in, and verified
                // in CI's. A one-hour difference is 0.025-0.111% of a 412x900 frame, well under
                // Roborazzi's 1% threshold, so the suite stayed green while the committed image
                // showed the wrong time - and the committed set is already internally inconsistent
                // (import-list-redesign-dark.png recorded on UTC, devices-list-redesign*.png on
                // BST). Pin it so a golden means the same thing on every machine.
                // Offline Robolectric: the runtimes come from the root :robolectricJars task.
                it.dependsOn(":robolectricJars")
                it.systemProperty("robolectric.offline", "true")
                it.systemProperty(
                    "robolectric.dependency.dir",
                    rootProject.layout.buildDirectory.dir("robolectric-jars").get().asFile.absolutePath,
                )
                it.systemProperty("user.timezone", "UTC")
                it.environment("TZ", "UTC")
            }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
    buildFeatures {
        buildConfig = true
        compose = true
    }
    packaging {
        jniLibs {
            // Store native libs uncompressed + page-aligned in the APK so the loader
            // can mmap them directly — required for 16 KB page-size devices (Android 15+).
            useLegacyPackaging = false
        }
    }
}

dependencies {
    implementation(libs.androidx.appcompat)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.ktx)
    implementation(libs.material)

    // --- DossierMD companion: API client, secure storage, Health Connect ---
    implementation(libs.retrofit)
    implementation(libs.retrofit.gson)
    // Which properties of a data class are nullable or have a default (data/AppGson.kt).
    implementation(libs.kotlin.metadata)
    implementation(libs.okhttp)
    implementation(libs.okhttp.logging)
    implementation(libs.okhttp.sse)
    implementation(libs.datastore.preferences)
    implementation(libs.coroutines.android)
    implementation(libs.work.runtime)
    implementation(libs.mlkit.doc.scanner)
    // On-device barcode scanning + CameraX preview/analysis for the food add-dialog.
    implementation(libs.mlkit.barcode.scanning)
    implementation(libs.camera.core)
    implementation(libs.camera.camera2)
    implementation(libs.camera.lifecycle)
    implementation(libs.camera.view)
    implementation(libs.health.connect)
    // QR generation for 2FA enrolment (otpauth:// → scannable code, generated on-device).
    implementation(libs.zxing.core)
    // Real OpenStreetMap basemap under GPS routes (free tiles, attribution in-map).
    implementation(libs.osmdroid.android)
    // Home-screen widgets (Jetpack Glance) — calendar + reminders on the launcher.
    implementation(libs.glance.appwidget)
    implementation(libs.glance.material3)
    // Wearable Data Layer — pushes the reduced glance payload to the :wear companion
    // (widget/WearSync.kt). Push only; the phone never reads anything back from the watch.
    implementation(libs.play.services.wearable)
    // Biometric app-lock (fingerprint/face unlock) + whole-app background detector.
    implementation(libs.androidx.biometric)
    implementation(libs.androidx.credentials)
    implementation(libs.androidx.exifinterface)
    implementation(libs.androidx.lifecycle.process)
    // Vetted crypto primitives (ML-KEM-768, SHA-3/SHAKE, P-256, X25519, Ed25519, Argon2id).
    implementation(libs.bouncycastle.bcprov)

    // Jetpack Compose (BOM-pinned)
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    implementation(libs.activity.compose)
    implementation(libs.navigation.compose)
    implementation(libs.lifecycle.viewmodel.compose)
    debugImplementation(libs.compose.ui.tooling)

    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.org.json)
    // The visual suite: Robolectric to run Compose on the JVM, Roborazzi to capture it.
    testImplementation(libs.robolectric)
    testImplementation(libs.roborazzi)
    testImplementation(libs.roborazzi.compose)
    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.compose.ui.test.junit4)
    // Compose's Robolectric idling calls Espresso.onIdle on the main thread. Left to resolve
    // transitively it is 3.5.1, which posts that wait through the main looper and deadlocked
    // forever behind a layout sync barrier (2026-11-13); 3.6+ waits in place on the main thread.
    // EspressoMainThreadIdleTest pins it.
    testImplementation(libs.androidx.espresso.core)
    // createComposeRule() needs an activity to host the content, and it comes from a manifest the
    // DEBUG variant merges in. testImplementation would not reach the merged manifest.
    debugImplementation(libs.compose.ui.test.manifest)
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    androidTestImplementation(libs.okhttp.mockwebserver)
    androidTestImplementation(libs.androidx.espresso.core)
    androidTestImplementation(libs.androidx.junit)
}

// Goldens live in the source tree, not build/: they ARE the assertion, so they are reviewed in a
// diff and travel with the code they describe. Re-record with `./gradlew :app:recordRoborazziDebug`
// and read the diff before committing — a golden that changed without a change to the screen is
// the suite telling you something.
roborazzi {
    outputDir.set(file("src/test/snapshots"))
}

// Physical-device dev loop: keep a loopback `mm.apiBaseUrl` working on a real phone.
//
// On a PHONE, 127.0.0.1 is the phone's OWN loopback — nothing listens there — so the app can
// only reach the host's API through `adb reverse`. That tunnel is ephemeral: it dies on every
// adb-server restart and every wireless-adb reconnect, and the app then simply "cannot connect"
// with no other symptom. Re-establish it on every debug install so the deploy and the tunnel
// cannot drift apart. The port is read back out of `apiBaseUrl` rather than repeated, and a
// non-loopback base URL (a host LAN IP, or the 10.0.2.2 emulator default) wires nothing at all.
val apiLoopbackPort: Int? = runCatching { URI(apiBaseUrl) }.getOrNull()
    ?.takeIf { it.host in setOf("127.0.0.1", "localhost", "::1") }
    ?.let { if (it.port != -1) it.port else if (it.scheme == "https") 443 else 80 }

if (apiLoopbackPort != null) {
    val adbReverse = tasks.register<Exec>("adbReverse") {
        group = "install"
        description = "Forwards the device's tcp:$apiLoopbackPort to this host, so a physical " +
            "phone can reach the local dev API at $apiBaseUrl"
        // Resolved the same way the SDK itself is (AGP 9 no longer exposes sdkDirectory).
        val adb = run {
            val props = Properties()
            val f = rootProject.file("local.properties")
            if (f.exists()) f.inputStream().use { props.load(it) }
            val sdkDir = props.getProperty("sdk.dir")
                ?: System.getenv("ANDROID_HOME")
                ?: System.getenv("ANDROID_SDK_ROOT")
                ?: "${System.getProperty("user.home")}/Android/Sdk"
            File(sdkDir, "platform-tools/adb")
        }
        commandLine(adb.absolutePath, "reverse", "tcp:$apiLoopbackPort", "tcp:$apiLoopbackPort")
        // No SDK, no adb server, or no device attached: never fail someone's build over it.
        onlyIf { adb.exists() }
        isIgnoreExitValue = true
    }
    tasks.matching { it.name.startsWith("install") && it.name.contains("Debug") }
        .configureEach { finalizedBy(adbReverse) }
}

// Package the shared synthetic/conformance fixtures, not the unrelated clinical fixtures.
val explanationFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../tests/fixtures")) { include("record_explanations_v1.json", "record_comparison_conformance_v1.json", "record_dates_v1.json", "auth_messages_v1.json", "recent_auth_v1.json", "connection_codes_v1.json", "report_sections_doctor_v1.json") }
    into(layout.buildDirectory.dir("generated/explanation-fixture"))
}
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/explanation-fixture").get().asFile)
android.sourceSets.getByName("androidTest").assets.srcDir(layout.buildDirectory.dir("generated/explanation-fixture").get().asFile)

tasks.named("preBuild") { dependsOn(explanationFixture) }

// A separate, narrowly included fixture shared by all account-format twin suites.
val accountFormatFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../tests/fixtures")) { include("account_format_v1.json") }
    into(layout.buildDirectory.dir("generated/account-format-fixture"))
}
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/account-format-fixture").get().asFile)

tasks.named("preBuild") { dependsOn(accountFormatFixture) }

// Shared onboarding goal-registry vectors (web ↔ Android ↔ iOS twins).
val onboardingGoalsFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../tests/fixtures")) { include("onboarding_goals_v1.json") }
    into(layout.buildDirectory.dir("generated/onboarding-goals-fixture"))
}
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/onboarding-goals-fixture").get().asFile)

tasks.named("preBuild") { dependsOn(onboardingGoalsFixture) }

// Only the shared Settings/navigation policy fixture belongs in these JVM resources.
val settingsNavigationFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../tests/fixtures")) { include("settings_navigation_v1.json") }
    into(layout.buildDirectory.dir("generated/settings-navigation-fixture"))
}
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/settings-navigation-fixture").get().asFile)
tasks.named("preBuild") { dependsOn(settingsNavigationFixture) }
tasks.matching { it.name.contains("UnitTest") && it.name.contains("JavaRes") }
    .configureEach { dependsOn(settingsNavigationFixture) }

// One shared conformance fixture; copied before JVM test resource processing.
val returnDestinationFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../tests/fixtures")) { include("return_destinations_v1.json") }
    into(layout.buildDirectory.dir("generated/return-destination-fixture"))
}
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/return-destination-fixture").get().asFile)
tasks.named("preBuild") { dependsOn(returnDestinationFixture) }
tasks.matching { it.name.contains("UnitTest") && it.name.contains("JavaRes") }
    .configureEach { dependsOn(returnDestinationFixture) }

// Canonical TNO server-key pins (shared/tno-pins.json) embedded into APK assets and JVM unit-test resources.
val tnoPinsFixture by tasks.registering(Sync::class) {
    from(rootProject.file("../shared")) { include("tno-pins.json") }
    into(layout.buildDirectory.dir("generated/tno-pins"))
}
android.sourceSets.getByName("main").assets.srcDir(layout.buildDirectory.dir("generated/tno-pins").get().asFile)
android.sourceSets.getByName("test").resources.srcDir(layout.buildDirectory.dir("generated/tno-pins").get().asFile)
tasks.named("preBuild") { dependsOn(tnoPinsFixture) }
tasks.matching { (it.name.contains("UnitTest") && it.name.contains("JavaRes")) || it.name.contains("Assets") }
    .configureEach { dependsOn(tnoPinsFixture) }
