import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "isobarlogger.viewer"
    compileSdk = 36

    defaultConfig {
        applicationId = "isobarlogger.viewer"
        minSdk = 26
        // 34 on purpose: from 35 on the app would have to draw behind the system bars, from 37 on it would have to ask for
        // access to the local network. Installing it directly works on all Android versions up to 17.
        targetSdk = 34
        versionCode = 3
        versionName = "1.2"
    }

    // The key that signs the published app is not in the repository. keystore.properties (storeFile, storePassword, keyAlias,
    // keyPassword) in the project folder points to it. Without that file, Android's debug key is used: such a build runs, but
    // cannot be installed over the published app.
    val keyFile = rootProject.file("keystore.properties")
    val signing = if (keyFile.exists()) signingConfigs.create("isobar") {
        val k = Properties().apply { keyFile.inputStream().use { load(it) } }
        storeFile = file(k.getProperty("storeFile"))
        storePassword = k.getProperty("storePassword")
        keyAlias = k.getProperty("keyAlias")
        keyPassword = k.getProperty("keyPassword")
    } else signingConfigs.getByName("debug")
    buildTypes {
        getByName("debug") { signingConfig = signing }
        getByName("release") { signingConfig = signing }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint {
        disable += listOf("ExpiredTargetSdkVersion", "OldTargetApi")
        abortOnError = false
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
