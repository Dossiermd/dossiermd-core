pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}
plugins {
    id("org.gradle.toolchains.foojay-resolver-convention") version "1.0.0"
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        // Google's official Maven Central mirror, for Robolectric's two large artifacts ONLY:
        // Maven Central answers our shared LAN IP with HTTP 429 for these ~150-200 MB jars.
        // The android-all runtimes' SHA-256 is pinned in build.gradle.kts (:robolectricJars);
        // nativeruntime-dist-compat (~165 MB) is a test dependency of Robolectric 4.18 itself.
        exclusiveContent {
            forRepository { maven("https://maven-central.storage-download.googleapis.com/maven2/") }
            filter {
                includeModule("org.robolectric", "android-all-instrumented")
                includeModule("org.robolectric", "nativeruntime-dist-compat")
            }
        }
        mavenCentral()
    }
}

rootProject.name = "Dossier MD"
include(":app")
// Wear OS companion — complications + a tile fed over the Data Layer by :app. Shares the
// applicationId (a Data Layer requirement) but no code; see wear/build.gradle.kts.
include(":wear")
// The operator console's own app (ADR-0084). It compiles a short list of :app's design files;
// see operator/build.gradle.kts.
include(":operator")
