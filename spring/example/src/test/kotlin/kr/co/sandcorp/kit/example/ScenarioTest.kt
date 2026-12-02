package kr.co.sandcorp.kit.example

import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status

/** S01 시나리오 — 스타터가 조립한 앱이 부팅하고, 오류 형식·운영 설정·구독 멱등·전화번호·바깥 HTTP 관문이 HTTP 로 보인다. */
@SpringBootTest
@AutoConfigureMockMvc
class ScenarioTest {
    @Autowired
    lateinit var mvc: MockMvc

    @Autowired
    lateinit var jdbc: JdbcTemplate

    /** 예제 DB 는 컨텍스트끼리 나눠 쓴다(같은 메모리 DB) — 다른 시나리오가 남긴 환영 기록에 이 시험의 개수가 흔들리지 않게 비운다. */
    @BeforeEach
    fun cleanWelcome() {
        jdbc.update("delete from welcome_log")
    }

    @Test
    fun `앱이 부팅하고 건강 확인에 답한다`() {
        mvc.perform(get("/healthz")).andExpect(status().isOk).andExpect(jsonPath("$.status").value("ok"))
    }

    @Test
    fun `키트 오류는 오류 형식으로 답한다`() {
        mvc.perform(get("/demo/rejected")).andExpect(status().isBadRequest)
            .andExpect(jsonPath("$.error").value("rejected"))
            .andExpect(jsonPath("$.fields.starts_at[0]").value("past"))
    }

    @Test
    fun `운영 설정은 선언 기본값으로 읽힌다`() {
        mvc.perform(get("/demo/cancel-hours")).andExpect(status().isOk).andExpect(jsonPath("$.hours").value(24))
    }

    @Test
    fun `같은 사건을 두 번 배달해도 구독자는 한 번 일한다`() {
        mvc.perform(post("/demo/import-committed/e-100")).andExpect(jsonPath("$.deliveries['demo.welcome_students']").value("DELIVERED"))
        mvc.perform(post("/demo/import-committed/e-100")).andExpect(jsonPath("$.deliveries['demo.welcome_students']").value("ALREADY_PROCESSED"))
        mvc.perform(get("/demo/welcome-count")).andExpect(jsonPath("$.count").value(1))
    }

    @Test
    fun `전화번호는 한 곳에서 읽는다`() {
        mvc.perform(get("/demo/phone/010-1234-5678"))
            .andExpect(jsonPath("$.canonical").value("+821012345678"))
            .andExpect(jsonPath("$.masked").value("010-****-5678"))
        mvc.perform(get("/demo/phone/010-123-4567")).andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("invalid_phone"))
    }

    @Test
    fun `사설 주소로 풀리는 바깥 주소는 연결 전에 거부된다`() {
        mvc.perform(get("/demo/fetch").param("url", "https://10.0.0.1/")).andExpect(status().isBadRequest)
            .andExpect(jsonPath("$.error").value("outbound_refused"))
            .andExpect(jsonPath("$.reason").value("private_address"))
    }
}
