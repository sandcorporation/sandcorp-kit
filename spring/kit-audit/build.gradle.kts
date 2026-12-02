plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
