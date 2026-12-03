import java.net.URI
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

val serviceAddress = providers.gradleProperty("zbzs.serviceOrigin")
    .orElse(providers.environmentVariable("ZBZS_ANDROID_ORIGIN"))
    .orElse("").get().trim()
val serviceOrigin = if (serviceAddress.isEmpty()) "" else {
    val uri = runCatching { URI(serviceAddress) }.getOrNull()
    check(uri != null && uri.scheme.equals("https", ignoreCase = true) && uri.host?.contains('%') == false &&
        uri.rawUserInfo == null && uri.rawPath in listOf("", "/") && uri.rawQuery == null &&
        uri.rawFragment == null && (uri.port == -1 || uri.port in 1..65535) &&
        uri.rawAuthority == (if (uri.port == -1) uri.host else "${uri.host}:${uri.port}")) {
        "zbzs.serviceOrigin / ZBZS_ANDROID_ORIGIN 必须是 HTTPS 根地址，只能包含协议、主机和可选端口。"
    }
    URI("https", null, uri.host, if (uri.port == 443) -1 else uri.port, null, null, null).toASCIIString()
}

val verifyReleaseServiceOrigin = tasks.register("verifyReleaseServiceOrigin") {
    val configured = serviceOrigin.isNotEmpty()
    doLast {
        check(configured) {
            "正式版缺少 HTTPS 服务地址。请设置 zbzs.serviceOrigin 或 ZBZS_ANDROID_ORIGIN。" +
                "Gradle 属性优先。若该属性为空，请填写地址或移除该属性。"
        }
    }
}

androidComponents {
    onVariants(selector().withBuildType("release")) { variant ->
        variant.lifecycleTasks.registerPreBuild(verifyReleaseServiceOrigin)
    }
}

android {
    namespace = "cn.zbzs.liveassistant"
    compileSdk = 36
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "cn.zbzs.liveassistant"
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
        buildConfigField("String", "SERVICE_ORIGIN", "\"$serviceOrigin\"")
    }
    buildFeatures {
        buildConfig = true
        compose = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }
dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation(platform("androidx.compose:compose-bom:2025.10.01"))
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
}
