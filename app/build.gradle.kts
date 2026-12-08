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
        versionCode = 14
        versionName = "1.5.1"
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
            // Signed with the debug key for now so the APK installs on a phone for testing.
            // Replace with a real upload key before publishing.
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

dependencies {
    implementation("io.github.junkfood02.youtubedl-android:library:0.18.1")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.webkit:webkit:1.12.1")
}
