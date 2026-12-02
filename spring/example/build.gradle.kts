plugins { id("kit.boot-application-conventions") }

dependencies {
    implementation(project(":kit-spring-boot-starter"))
    implementation("org.springframework.boot:spring-boot-starter-web")
    runtimeOnly("com.h2database:h2")
}
