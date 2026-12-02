package kr.co.sandcorp.kit.example

import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.spring.BearerRejectedListener
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Component
import java.util.concurrent.CopyOnWriteArrayList

/** 거절 사유 훅 데모(`ON_BEARER_REJECTED`) — 401 직전에 사유를 로그·계측으로 받는다. 응답은 바뀌지 않는다. */
@Component
class BearerRejections : BearerRejectedListener {
    private val log = LoggerFactory.getLogger("example.auth")

    /** 최근에 받은 사유(시험이 읽는다). */
    val reasons = CopyOnWriteArrayList<String>()

    override fun rejected(request: HttpServletRequest, reason: String) {
        reasons += reason
        log.info("bearer 거절 {} {}", request.requestURI, reason)
    }
}
