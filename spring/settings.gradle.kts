rootProject.name = "sandcorp-kit-spring"

pluginManagement {
    includeBuild("build-logic")
    repositories {
        gradlePluginPortal()
        mavenCentral()
    }
}

plugins {
    // 빌드 대상 JDK(toolchain)가 이 기계에 없으면 내려받는다. 의존성 해석과는 무관하다.
    id("org.gradle.toolchains.foojay-resolver-convention") version "1.0.0"
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        mavenCentral()
    }
}

include(
    "kit-core",
    "kit-audit",
    "kit-perm",
    "kit-auth",
    "kit-mcp",
    "kit-notify",
    "kit-sheets",
    "kit-ai",
    "kit-spring-boot-starter",
    "conformance",
    "example",
)
