plugins { id("kit.library-conventions") }

// 적합성 벡터(`spec/vectors/`) 읽기·실행 도우미. 시험에서만 쓰고 납품하지 않는다.
tasks.withType<PublishToMavenRepository>().configureEach { enabled = false }

dependencies {
    api(project(":kit-core"))
    api("tools.jackson.core:jackson-databind")
    api("org.junit.jupiter:junit-jupiter-api")
}
