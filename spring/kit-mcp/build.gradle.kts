plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-audit"))
    api(project(":kit-perm"))
    api(project(":kit-auth"))

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
