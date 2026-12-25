import java.security.KeyStore
import java.security.MessageDigest

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Phone type to build for. Real phones are arm64; pass -Phx.abi=x86_64 for the emulator.
val targetAbi = (findProperty("hx.abi") as String?) ?: "arm64-v8a"

android {
    namespace = "com.husnexa.downloader"
    // Target the newest Android (16). Google Play requires new apps and updates to target a
    // recent version every year; bump both numbers when a new Android comes out.
    compileSdk = 36

    defaultConfig {
        applicationId = "com.husnexa.downloader"
        minSdk = 24
        targetSdk = 36
        versionCode = 17
        versionName = "1.5.4"
        ndk { abiFilters += targetAbi }
    }

    // github: the APK shared directly; updates itself from GitHub Releases.
    // play:   the Play Store build; Play updates it, so no self-update and no install permission.
    flavorDimensions += "store"
    productFlavors {
        create("github") {
            dimension = "store"
            buildConfigField("boolean", "SELF_UPDATE", "true")
            // GitHub repository whose releases carry the Husnexa APK (owner/name).
            buildConfigField("String", "UPDATE_REPO", "\"Husnexa/Husnexa-Video-Status-Saver\"")
        }
        create("play") {
            dimension = "store"
            buildConfigField("boolean", "SELF_UPDATE", "false")
            buildConfigField("String", "UPDATE_REPO", "\"\"")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // Every public release so far is signed with this PC's debug key. Android only installs
            // an update signed with the same key, so releases must keep using it (see checkSigningKey).
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    packaging {
        // youtubedl-android runs python/ffmpeg/qjs as executables, so they must be extracted.
        jniLibs {
            useLegacyPackaging = true
            // Slimmer bundles from tools/slim_native.py (in src/main/jniLibs) replace the library's.
            pickFirsts += listOf("**/libpython.zip.so", "**/libffmpeg.zip.so")
        }
        resources {
            excludes += listOf("META-INF/*.version", "META-INF/LICENSE*", "META-INF/NOTICE*", "kotlin/**", "DebugProbesKt.bin")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { buildConfig = true }
}

// SHA-256 of the certificate all public releases are signed with (it is public: it is in every APK).
val releaseCertificate = "46851de8"

/** Warns loudly when a release would be signed with another key: phones would refuse it as an update. */
val checkSigningKey by tasks.registering {
    val keystore = android.signingConfigs.getByName("debug").storeFile
    doLast {
        val actual = if (keystore == null || !keystore.isFile) "missing" else {
            val store = KeyStore.getInstance(keystore, "android".toCharArray())
            MessageDigest.getInstance("SHA-256")
                .digest(store.getCertificate("androiddebugkey").encoded).joinToString("") { "%02x".format(it) }
        }
        if (!actual.startsWith(releaseCertificate)) logger.error(
            "WARNING: this release is NOT signed with the key of the public releases ($actual). " +
                "Fine for your own copy, but phones with Husnexa installed can't update to it.")
        else logger.lifecycle("Signing key: same as the public releases.")
    }
}
tasks.matching { it.name.startsWith("package") && it.name.endsWith("Release") }.configureEach { dependsOn(checkSigningKey) }

dependencies {
    implementation("io.github.junkfood02.youtubedl-android:library:0.18.1")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.webkit:webkit:1.12.1")
}
