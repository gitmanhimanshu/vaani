plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.saathi.agent"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.saathi.agent"
        minSdk = 30          // Android 11+: needed for AccessibilityService.takeScreenshot()
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        ndk {
            // Phones are 64-bit ARM; leaving out the other CPU types keeps the APK small
            abiFilters += "arm64-v8a"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    // WebSocket to the Saathi server
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // On-device OCR (Devanagari model also reads English/Latin text)
    implementation("com.google.mlkit:text-recognition-devanagari:16.0.1")
    // On-device Silero voice-activity detection (sherpa-onnx 2.0.3, Apache-2.0,
    // from github.com/k2-fsa/sherpa-onnx/releases). Model: src/main/assets/silero_vad.onnx
    implementation(files("libs/sherpa-onnx-static-link-onnxruntime-2.0.3.aar"))
}
