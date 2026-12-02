plugins { id("kit.library-conventions") }

dependencies {
    api(project(":kit-core"))
    api(project(":kit-perm"))
    api(project(":kit-audit"))
    // 엑셀: 쓰기는 SXSSF(스트리밍), 읽기는 OPC·공유 문자열·스타일 + 직접 쓴 SAX(행 한도·수식 칸을 값 읽기 전에 본다).
    api("org.apache.poi:poi-ooxml:5.5.1")

    testImplementation(project(":conformance"))
    testImplementation("org.springframework.boot:spring-boot-starter-data-jpa-test")
    testRuntimeOnly("com.h2database:h2")
}
