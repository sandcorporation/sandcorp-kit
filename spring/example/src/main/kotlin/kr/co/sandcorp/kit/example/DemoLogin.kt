package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.auth.SessionLogin
import kr.co.sandcorp.kit.spring.HttpAuthSession
import kr.co.sandcorp.kit.spring.KitSessionUser
import org.springframework.beans.factory.ObjectProvider
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration

/** 데모 로그인 — 데모 모드에서는 `X-Demo-User` 머리가 먼저, 없으면 키트 세션 로그인이 로그인한 사용자다. */
@Configuration
@ConditionalOnProperty("sandcorp.kit.demo-mode", havingValue = "true")
class DemoLogin {
    @Bean
    fun kitSessionUser(login: ObjectProvider<SessionLogin>): KitSessionUser =
        KitSessionUser { it.getHeader("X-Demo-User")?.takeIf(String::isNotBlank) ?: login.ifAvailable?.sessionUser(HttpAuthSession(it))?.id }
}
