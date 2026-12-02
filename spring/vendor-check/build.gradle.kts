plugins {
    kotlin("jvm") version "2.4.21"
    kotlin("plugin.spring") version "2.4.21"
    id("org.springframework.boot") version "4.1.3"
}

dependencyLocking { lockAllConfigurations() }

kotlin { jvmToolchain(21) }

dependencies {
    implementation("kr.co.sandcorp.kit:kit-spring-boot-starter:${providers.gradleProperty("kitVersion").get()}")
    implementation("org.springframework.boot:spring-boot-starter-web")
    runtimeOnly("com.h2database:h2")

    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

tasks.test { useJUnitPlatform() }
