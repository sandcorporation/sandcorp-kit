plugins {
    id("kit.library-conventions")
    id("org.springframework.boot")
}

tasks.withType<PublishToMavenRepository>().configureEach { enabled = false }
