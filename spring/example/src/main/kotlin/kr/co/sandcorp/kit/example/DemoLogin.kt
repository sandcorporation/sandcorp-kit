package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.spring.KitSessionUser
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration

/** 데모 로그인 — 데모 모드에서만 `X-Demo-User` 머리가 로그인한 사용자다. 실제 앱은 세션·토큰으로 [KitSessionUser] 를 낸다. */
@Configuration
@ConditionalOnProperty("sandcorp.kit.demo-mode", havingValue = "true")
class DemoLogin {
    @Bean
    fun kitSessionUser(): KitSessionUser = KitSessionUser { it.getHeader("X-Demo-User")?.takeIf(String::isNotBlank) }
}
