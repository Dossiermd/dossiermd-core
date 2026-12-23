plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.about.libraries)
    // Golden-image screenshots of the tile + the complications. The goldens are checked in
    // (see the `roborazzi` block below) because they are the assertion, not build output.
    alias(libs.plugins.roborazzi)
    alias(libs.plugins.test.retry)
    // Code coverage for JVM unit tests (mirrors :app).
    jacoco
}

// Pin JaCoCo to a release that supports JDK 21, which the Gradle daemon runs on.
jacoco { toolVersion = "0.8.12" }

// On CI, rerun a failed test once in the same build: a few load-sensitive tests can fail on a busy
// runner, and a whole-job rerun costs ~40 min. A test that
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

// Robolectric loads the classes under test in its OWN sandbox classloader, and JaCoCo skips
// classes it can't attribute to a source location — so without this every Robolectric-exercised
// class reports 0%, and the coverage artifact reads as "the Wear suite tests nothing". The
// jdk.internal exclusion is required alongside it: JaCoCo cannot instrument those and fails the
// JVM if it tries.
tasks.withType<Test>().configureEach {
    extensions.configure<JacocoTaskExtension> {
        isIncludeNoLocationClasses = true
        excludes = listOf("jdk.internal.*")
    }
}

// Mirrors :app's release wiring so a tagged build produces a watch APK that matches the phone.
val appVersionName: String = (project.findProperty("mm.versionName") as String?) ?: "1.0"
val appVersionCode: Int = (project.findProperty("mm.versionCode") as String?)?.toInt() ?: 1

// The Wearable Data Layer only delivers between apps that share BOTH the applicationId and the
// signing certificate, so the watch APK must be signed with the phone's key — same env contract
// as :app (the release job exports these).
val releaseKeystoreFile: String? = System.getenv("ANDROID_KEYSTORE_FILE")
val releaseKeystorePassword: String? = System.getenv("ANDROID_KEYSTORE_PASSWORD")
val releaseKeyAlias: String? = System.getenv("ANDROID_KEY_ALIAS")
val releaseKeyPassword: String? = System.getenv("ANDROID_KEY_PASSWORD")
val hasReleaseSigning =
    !releaseKeystoreFile.isNullOrBlank() && !releaseKeystorePassword.isNullOrBlank() &&
        !releaseKeyAlias.isNullOrBlank() && !releaseKeyPassword.isNullOrBlank()

// Share dependency texts, excluding the phone's custom font entries and OFL notices.
val wearLicenceConfig = tasks.register<Sync>("prepareWearLicenceConfig") {
    from(rootProject.file("licences/config")) {
        // The fonts and the CameraX notice override are phone-only: Wear ships neither.
        exclude("libraries/hanken-grotesk.json", "libraries/newsreader.json",
            "libraries/camera-core.json",
            "licenses/hanken-grotesk-ofl.json", "licenses/newsreader-ofl.json")
    }
    into(layout.buildDirectory.dir("generated/licence-config"))
}
tasks.matching { it.name.startsWith("prepareLibraryDefinitions") }.configureEach {
    dependsOn(wearLicenceConfig)
}

// Ship the resolved dependency notices and full SPDX texts in each APK, offline.
aboutLibraries {
    offlineMode.set(true)
    collect {
        includePlatform.set(false)
        configPath.set(layout.buildDirectory.dir("generated/licence-config"))
    }
    // requireLicense reports declarations; verify.gradle enforces declaration/full-text failures.
    library { requireLicense.set(true) }
}
apply(from = rootProject.file("licences/verify.gradle"))

android {
    sourceSets.getByName("test").kotlin.directories.add("../testShared/java")
    // Own namespace so the generated R/BuildConfig don't collide with :app…
    namespace = "com.dossiermd.wear"
    compileSdk {
        version = release(37)
    }

    defaultConfig {
        // …but the SAME applicationId: the Data Layer routes data items by package name, and a
        // watch app under a different id would simply never receive them.
        applicationId = "com.dossiermd"
        // Wear OS 2 (API 26-28) AND Wear OS 3+ (API 30+) from ONE source set.
        //
        // This is 26 rather than 30 because every dependency we use already supports it —
        // `watchface-complications-data-source`, `tiles` and `protolayout` are all
        // minSdkVersion 26 in their own manifests, and play-services-wearable is 23. The
        // complication contract is the same on both generations too: the manifest declares the
        // legacy `android.support.wearable.complications.*` action and meta-data, which is what
        // the AndroidX data-source library binds to on Wear 2 and Wear 3 alike.
        //
        // 26 (Android 8.0) is the floor those libraries set, and it covers the Wear 2 fleet that
        // matters — Fossil Gen 5 and Gen 4 are API 28 and 26. Anything older predates Wear 2.0's
        // standalone-app support and could not install a separate watch APK anyway.
        //
        // Keep NewApi lint green: this module must not call an API above 26 unguarded.
        minSdk = 26
        targetSdk = 36
        versionCode = appVersionCode
        versionName = appVersionName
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
            // Produce JaCoCo exec data from `testDebugUnitTest`; AGP then auto-generates
            // `createDebugUnitTestCoverageReport`. CI already runs that task UNQUALIFIED, so
            // enabling it here is what makes the wear suite ride the existing gate.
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
            isReturnDefaultValues = true
            // Robolectric reads the merged manifest and the module's resources; without this it
            // sees neither, so the manifest assertions and the tile's Text elements would fail.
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
                // Native-graphics rasterisation of a 454x454 watch face is memory-hungry.
                it.maxHeapSize = "2g"
                // Same reason as :app — a golden that renders a clock must not depend on the
                // recording machine's zone (see the note in app/build.gradle.kts).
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
}

// Goldens live in the source tree, not build/: they ARE the assertion, so they are reviewed in
// a diff and travel with the code. Re-record with `./gradlew :wear:recordRoborazziDebug`.
roborazzi {
    outputDir.set(file("src/test/snapshots"))
}

dependencies {
    implementation(libs.androidx.core.ktx)
    // Receives the glance payload pushed by the phone (:app widget/WearSync.kt).
    implementation(libs.play.services.wearable)
    // Watch-face complications (readiness / doses / next time / latest reading).
    implementation(libs.wear.complications.data.source)
    // The tile + its layout DSL. protolayout-material is the Material 2 builder set — its
    // CircularProgressIndicator takes a real progress value, which is the whole reason the tile
    // can show the readiness ring that Glance can't draw on the phone.
    implementation(libs.wear.tiles)
    implementation(libs.protolayout)
    implementation(libs.protolayout.material)
    implementation(libs.concurrent.futures)

    testImplementation(libs.junit)
    // Real org.json on the JVM test classpath — android.jar's is a stub returning null.
    testImplementation(libs.org.json)
    // Runs the services, the tile and the manifest on the JVM. Without it the watch surfaces
    // could only ever be checked by compiling them.
    testImplementation(libs.robolectric)
    testImplementation(libs.roborazzi)
    // Inflates the tile's protolayout into real Views (behavioural assertions + goldens).
    // DEBUG, not test: the renderer needs `androidx.wear.protolayout.renderer.R`, and AGP only
    // generates an AAR's R class for a dependency of the VARIANT — a testImplementation AAR fails
    // at runtime with NoClassDefFoundError on R$style. The release watch APK is unaffected.
    debugImplementation(libs.wear.tiles.renderer)
    // Drives ReadinessTileService through its binder — onTileRequest is protected.
    testImplementation(libs.wear.tiles.testing)
    // Draws a ComplicationData the way a watch face does, so it can be captured.
    // debug for the same reason as the tile renderer above — it needs its own R$color.
    debugImplementation(libs.wear.complications.rendering)
}
