plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.about.libraries)
    alias(libs.plugins.compose.compiler)
    alias(libs.plugins.test.retry)
    // Code coverage for JVM unit tests (mirrors :app).
    jacoco
}

// Pin JaCoCo to a release that supports JDK 21, which the Gradle daemon runs on.
jacoco { toolVersion = "0.8.12" }

// On CI, rerun a failed test once in the same build (the same rule as :app).
tasks.withType<Test>().configureEach {
    extensions.configure<org.gradle.testretry.TestRetryTaskExtension> {
        if (System.getenv("CI") != null) {
            maxRetries.set(1)
            maxFailures.set(25)
            failOnPassedAfterRetry.set(false)
        }
    }
    // Robolectric loads the app's classes in its own class loader, with no source location: without
    // this they all count as untested (see :wear).
    extensions.configure<JacocoTaskExtension> {
        isIncludeNoLocationClasses = true
        excludes = listOf("jdk.internal.*")
    }
}

val appVersionName: String = (project.findProperty("mm.versionName") as String?) ?: "1.0"
val appVersionCode: Int = (project.findProperty("mm.versionCode") as String?)?.toInt() ?: 1

// Release signing from the environment, as :app.
val releaseKeystoreFile: String? = System.getenv("ANDROID_KEYSTORE_FILE")
val releaseKeystorePassword: String? = System.getenv("ANDROID_KEYSTORE_PASSWORD")
val releaseKeyAlias: String? = System.getenv("ANDROID_KEY_ALIAS")
val releaseKeyPassword: String? = System.getenv("ANDROID_KEY_PASSWORD")
val hasReleaseSigning =
    !releaseKeystoreFile.isNullOrBlank() && !releaseKeystorePassword.isNullOrBlank() &&
        !releaseKeyAlias.isNullOrBlank() && !releaseKeyPassword.isNullOrBlank()

// The pages that an extension adds (ADR-0063): the folder that -Pdm.operatorExtension names, with
// `main` and `test` in it, or the empty registry in src/stub. CI names the checkout's extension tree
// (scripts/load_extension_env.py), which may have such a folder.
val operatorExtension = (project.findProperty("dm.operatorExtension") as String?)?.takeIf { it.isNotBlank() }
    ?.let { rootProject.file(it) }
    ?: providers.environmentVariable("DM_EXTENSION_DIR").orNull?.takeIf { it.isNotBlank() }
        ?.let { rootProject.file("../$it/operator") }?.takeIf { it.isDirectory }
operatorExtension?.let { require(it.resolve("main").isDirectory) { "No operator extension at $it" } }

// The design system and the JSON reader are the patient app's own files, compiled here as they are.
// Each one is named, so nothing that handles a patient's data can slip into this app. A listed file
// may only use what this list (or this module) also has.
val sharedSources = tasks.register<Sync>("sharedSources") {
    from(rootProject.file("app/src/main/java")) {
        include(
            "com/dossiermd/DevLog.kt",
            "com/dossiermd/data/AppGson.kt",
            "com/dossiermd/ui/BrandMark.kt",
            "com/dossiermd/ui/BrandMarkPaths.kt",
            "com/dossiermd/ui/CameraScannerPreview.kt",
            "com/dossiermd/ui/Cards.kt",
            "com/dossiermd/ui/FocusHandoff.kt",
            "com/dossiermd/ui/SecureWindow.kt",
            "com/dossiermd/ui/design/AnnouncedAs.kt",
            "com/dossiermd/ui/design/AppWindows.kt",
            "com/dossiermd/ui/design/Buttons.kt",
            "com/dossiermd/ui/design/ConfirmDialog.kt",
            "com/dossiermd/ui/design/FormDialog.kt",
            "com/dossiermd/ui/design/Pill.kt",
            "com/dossiermd/ui/design/StatusTag.kt",
            "com/dossiermd/ui/design/TextField.kt",
            "com/dossiermd/ui/design/WriteError.kt",
            "com/dossiermd/ui/theme/*.kt",
        )
    }
    into(layout.buildDirectory.dir("generated/shared/java"))
}
val sharedResources = tasks.register<Sync>("sharedResources") {
    from(rootProject.file("app/src/main/res")) {
        include(
            "font/*.ttf",
            "drawable/ic_launcher_foreground.xml",
            "drawable/ic_launcher_monochrome.xml",
            "values/colors.xml",
            "values/themes.xml",
            "values-night/themes.xml",
            "xml/backup_rules.xml",
            "xml/data_extraction_rules.xml",
        )
    }
    // The licence screen leads with the repository's own notice.
    from(rootProject.file("../NOTICE")) {
        rename { "dossiermd_notice.txt" }
        into("raw")
    }
    into(layout.buildDirectory.dir("generated/shared/res"))
}
// The taps every Compose test uses, which wait for their node.
val sharedTestSources = tasks.register<Sync>("sharedTestSources") {
    from(rootProject.file("app/src/test/java")) {
        include("com/dossiermd/NoTapRipple.kt", "com/dossiermd/ui/SteadyActions.kt")
    }
    into(layout.buildDirectory.dir("generated/shared/testJava"))
}
tasks.named("preBuild") { dependsOn(sharedSources, sharedResources, sharedTestSources) }

// Ship the resolved dependency notices and full SPDX texts in the APK, offline.
aboutLibraries {
    offlineMode.set(true)
    collect {
        includePlatform.set(false)
        configPath.set(rootProject.layout.projectDirectory.dir("licences/config"))
    }
    library { requireLicense.set(true) }
}
apply(from = rootProject.file("licences/verify.gradle"))

android {
    sourceSets.getByName("main") {
        kotlin.directories.add("../licences/src/main/java")
        kotlin.directories.add(layout.buildDirectory.dir("generated/shared/java").get().asFile.path)
        kotlin.directories.add(operatorExtension?.resolve("main")?.path ?: "src/stub/java")
        res.directories.add(layout.buildDirectory.dir("generated/shared/res").get().asFile.path)
    }
    sourceSets.getByName("test") {
        kotlin.directories.add(layout.buildDirectory.dir("generated/shared/testJava").get().asFile.path)
        operatorExtension?.let { kotlin.directories.add(it.resolve("test").path) }
        resources.directories.add("../../tests/fixtures")
    }
    // The shared files read com.dossiermd.R and com.dossiermd.BuildConfig.
    namespace = "com.dossiermd"
    compileSdk {
        version = release(37)
    }

    defaultConfig {
        applicationId = "com.dossiermd.operator"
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
            enableUnitTestCoverage = true
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            // The same reflection (AppGson, ML Kit) as the patient app, so the same rules.
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                rootProject.file("app/proguard-rules.pro"),
            )
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }
    testOptions {
        unitTests {
            isReturnDefaultValues = true
            isIncludeAndroidResources = true
            all {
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
                it.maxHeapSize = "2g"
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
            // Page-aligned native libraries, for 16 KB page-size devices (as :app).
            useLegacyPackaging = false
        }
    }
}

dependencies {
    implementation(libs.androidx.appcompat)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.ktx)
    implementation(libs.material)
    implementation(libs.retrofit)
    implementation(libs.retrofit.gson)
    implementation(libs.kotlin.metadata)
    implementation(libs.okhttp)
    implementation(libs.coroutines.android)
    // Reads the pairing QR code, on the device.
    implementation(libs.mlkit.barcode.scanning)
    implementation(libs.camera.core)
    implementation(libs.camera.camera2)
    implementation(libs.camera.lifecycle)
    implementation(libs.camera.view)
    implementation(libs.androidx.biometric)

    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    implementation(libs.activity.compose)
    implementation(libs.lifecycle.viewmodel.compose)

    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.robolectric)
    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.compose.ui.test.junit4)
    // Never the transitive 3.5.1, which can deadlock under Robolectric (see :app).
    testImplementation(libs.androidx.espresso.core)
    debugImplementation(libs.compose.ui.test.manifest)
}
