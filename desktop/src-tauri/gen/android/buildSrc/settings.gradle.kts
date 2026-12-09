// Where buildSrc finds the `kotlin-dsl` plugin and the Kotlin it needs.
//
// Without this file Gradle asks only the Gradle Plugin Portal, which forwards requests
// for Kotlin to Maven Central (repo.maven.apache.org). Maven Central rate-limits the
// shared addresses of CI runners with HTTP 429, and one refused request fails the
// build. Google's mirror of Maven Central is asked first, so those requests never
// reach Maven Central; the Plugin Portal still serves what only it has.
pluginManagement {
    repositories {
        google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/") {
            name = "MavenCentralGoogleMirror"
        }
        gradlePluginPortal()
    }
}
