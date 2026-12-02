package kr.co.sandcorp.kit.spring

import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.kitCause
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.condition.ConditionalOnClass
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.context.annotation.Bean
import org.springframework.http.HttpHeaders
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.RestControllerAdvice

/** HTTP 경계 — 키트 오류는 오류 형식(`{error, message, fields, …}`)으로, 설정 오류는 500 `internal_error` 로만 답한다. */
@AutoConfiguration(after = [KitAutoConfiguration::class])
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
@ConditionalOnClass(RestControllerAdvice::class)
class KitWebAutoConfiguration {
    @Bean
    fun kitErrorAdvice(boundary: ErrorBoundary): KitErrorAdvice = KitErrorAdvice(boundary)
}

@RestControllerAdvice
class KitErrorAdvice(private val boundary: ErrorBoundary) {
    @ExceptionHandler(KitException::class)
    fun kit(error: KitException): ResponseEntity<Map<String, Any>> = answer(boundary.httpAnswer(error))

    /** 영속 계층이 감싼 키트 오류(저장 때 테넌트 가드의 `cross_tenant_reference` 등)는 풀어서 답한다. 아니면 그대로 던진다. */
    @ExceptionHandler(org.springframework.dao.DataAccessException::class, jakarta.persistence.PersistenceException::class, org.springframework.transaction.TransactionException::class)
    fun wrapped(error: Exception): ResponseEntity<Map<String, Any>> = answer(boundary.httpAnswer(error.kitCause() ?: throw error))

    @ExceptionHandler(KitConfigError::class)
    fun config(error: KitConfigError): ResponseEntity<Map<String, Any>> = answer(boundary.httpConfigAnswer(error))

    private fun answer(answer: kr.co.sandcorp.kit.core.errors.HttpAnswer): ResponseEntity<Map<String, Any>> {
        val headers = HttpHeaders()
        answer.headers.forEach { (name, value) -> headers.add(name, value) }
        return ResponseEntity.status(answer.status).headers(headers).body(answer.body)
    }
}
