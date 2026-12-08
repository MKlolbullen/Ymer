buildscript {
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
        classpath("com.android.tools.build:gradle:9.3.1")
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.2.10")
    }
}

allprojects {
    repositories {
        google()
        // Google's mirror of Maven Central, asked first: Maven Central itself rate-limits
        // CI runners (HTTP 429). mavenCentral() stays as the fallback.
        maven("https://maven-central.storage-download.googleapis.com/maven2/") {
            name = "MavenCentralGoogleMirror"
        }
        mavenCentral()
    }
}

tasks.register("clean").configure {
    delete("build")
}

