package kr.co.sandcorp.kit.spring.boundary

import kr.co.sandcorp.kit.auth.ResetMailer
import kr.co.sandcorp.kit.auth.testing.MemoryUsers
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.context.annotation.Bean
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RestController

/** 스타터 경계 시험의 앱 — 스타터 자동 구성만 얹고, 사용자 표는 메모리, 재설정 메일은 모은다. 시험 전용 입구 하나(`/api/probe`)를 둔다. */
@SpringBootApplication
class BoundaryTestApp {
    @Bean
    fun users(): MemoryUsers = MemoryUsers()

    @Bean
    fun mails(): MutableList<Pair<String, String>> = mutableListOf()

    @Bean
    fun resetMailer(mails: MutableList<Pair<String, String>>): ResetMailer = ResetMailer { user, link, _ -> mails += user.id to link }
}

/** 앱이 새로 낸 세션 쓰기 입구 — 따로 손대지 않아도 CSRF 훑기 시험이 덮는다. */
@RestController
class ProbeController {
    @PostMapping("/api/probe")
    fun write(): Map<String, Any?> = mapOf("ok" to true)

    @GetMapping("/api/probe")
    fun read(): Map<String, Any?> = mapOf("ok" to true)
}

/** 사건 배달 시험의 구독자 — 스타터가 `@KitSubscriber` 를 모아 등록하고 `core.event` 처리기가 워커 배달로 부른다. */
@org.springframework.stereotype.Component
class ProbeSubscriber {
    val seen = java.util.concurrent.CopyOnWriteArrayList<String>()

    @kr.co.sandcorp.kit.core.events.KitSubscriber("sheets.import.committed", "boundary.probe")
    fun on(event: kr.co.sandcorp.kit.core.events.EventEnvelope) {
        seen += "${event.eventId}:${event.payload["id"]}"
    }
}
