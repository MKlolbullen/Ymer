plugins {
    `kotlin-dsl`
}

gradlePlugin {
    plugins {
        create("pluginsForCoolKids") {
            id = "rust"
            implementationClass = "RustPlugin"
        }
    }
}

repositories {
    google()
    // Google's mirror of Maven Central, asked first: Maven Central itself rate-limits
    // CI runners (HTTP 429). mavenCentral() stays as the fallback.
    maven("https://maven-central.storage-download.googleapis.com/maven2/") {
        name = "MavenCentralGoogleMirror"
    }
    mavenCentral()
}

dependencies {
    compileOnly(gradleApi())
    implementation("com.android.tools.build:gradle:9.3.1")
}

