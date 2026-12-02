rootProject.name = "customer-sample"

// 고객 저장소 꼴 — 키트는 `vendor/maven`(로컬 Maven 저장소 배치)에서만, 나머지 제3자는 공개 저장소에서 잠금·검증 해시로만 받는다.
// 샌드코프 저장소·레지스트리를 쓰지 않는다. `vendor/` 는 시험 스크립트가 `-PvendorDir=<경로>` 로 가리킨다(고객 저장소는 `vendor`).
pluginManagement {
    repositories {
        gradlePluginPortal()
        mavenCentral()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        maven {
            url = uri(providers.gradleProperty("vendorDir").map { "$it/maven" }.getOrElse("vendor/maven"))
            content { includeGroup("kr.co.sandcorp.kit") }
        }
        mavenCentral { content { excludeGroup("kr.co.sandcorp.kit") } }
    }
}
