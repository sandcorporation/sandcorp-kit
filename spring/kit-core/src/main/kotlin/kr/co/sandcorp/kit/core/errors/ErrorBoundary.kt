package kr.co.sandcorp.kit.core.errors

import org.slf4j.LoggerFactory

/** 키트 오류로 답한 뒤 보내는 사건(Django `kit_error_answered`). 감사 모듈이 보안 기록을 남긴다. */
data class KitErrorAnswered(val error: KitException)

/** 운영 알림(Django `kit_ops_alert`) — 설정 오류·워커 사람 확인. */
data class KitOpsAlert(val boundary: String, val error: Any)

/** 워커 거부 보안 기록(Django `kit_worker_denied`). */
data class KitWorkerDenied(val error: KitException, val source: String)

/** HTTP 응답 값 — 본문은 오류 형식. */
data class HttpAnswer(val status: Int, val body: Map<String, Any>, val headers: Map<String, String> = emptyMap())

/** 관리 명령의 종료. */
data class CliExit(val returnCode: Int, val message: String)

enum class WorkerAction { RETRY, FAIL, UNKNOWN }

/** 워커가 할 일(Django `Outcome`). */
data class Outcome(val action: WorkerAction, val error: String, val alert: Boolean = false, val security: Boolean = false)

enum class Phase { SEND, RUN }

/** 공개 경계마다 같은 변환을 쓰는 한 곳(`spec/modules/core.md` 「오류 계약표」). */
class ErrorBoundary(private val publish: (Any) -> Unit = {}) {
    private val ops = LoggerFactory.getLogger("sandcorp.kit.ops")

    fun body(code: String, message: String, fields: FieldErrors = emptyMap(), extra: Map<String, String> = emptyMap()): Map<String, Any> {
        val body = linkedMapOf<String, Any>("error" to code, "message" to message, "fields" to fields.mapValues { it.value.toList() })
        for ((key, value) in extra) {
            require(key !in body) { "오류 형식의 고정 키는 덮어쓸 수 없다: $key" }
            body[key] = value
        }
        return body
    }

    /** 키트 오류의 HTTP 응답. 받는 쪽(감사)이 보안 기록을 남기도록 [KitErrorAnswered] 를 보낸다. */
    fun httpAnswer(error: KitException): HttpAnswer {
        robust(KitErrorAnswered(error))
        return HttpAnswer(error.status, body(error.code, error.message.orEmpty(), error.fields, error.extra), error.headers())
    }

    /** HTTP 경계의 설정 오류 — 500 `internal_error`(클래스 이름·메시지 없음) + 운영 로그·알림. */
    fun httpConfigAnswer(error: KitConfigError): HttpAnswer {
        configFailure("http", error)
        return HttpAnswer(500, body("internal_error", "내부 오류가 났다"))
    }

    /** 관리 명령 — 키트 오류는 `<code>: <메시지>`, 설정 오류는 `설정 오류(<클래스>): <메시지>`. 종료 코드 1. */
    fun cliExit(error: Throwable): CliExit = when (error) {
        is KitException -> CliExit(1, "${error.code}: ${error.message}")
        else -> {
            configFailure("cli", error)
            CliExit(1, "설정 오류(${error.javaClass.simpleName}): ${error.message}")
        }
    }

    fun configFailure(boundary: String, error: Throwable) {
        ops.error("설정 오류({}) {}: {}", boundary, error.javaClass.simpleName, error.message, error)
        robust(KitOpsAlert(boundary, error))
    }

    /** 워커 결과 표(`spec/modules/core.md` 「워커 결과」). */
    fun workerOutcome(error: Throwable, phase: Phase): Outcome {
        val text = workerText(error, phase)
        if (error is KitConfigError) return Outcome(WorkerAction.FAIL, text, alert = true)
        if (error !is KitException) return Outcome(WorkerAction.RETRY, text)
        return when (val branch = branchOf(error.javaClass)) {
            NeedsHuman::class.java ->
                if (phase == Phase.SEND) Outcome(WorkerAction.UNKNOWN, text, alert = true)
                else Outcome(WorkerAction.FAIL, "needs_human:${error.code}", alert = true)
            Rejected::class.java, NotFound::class.java, Conflict::class.java, NotPermitted::class.java ->
                Outcome(WorkerAction.FAIL, text, security = branch == NotPermitted::class.java)
            else -> Outcome(WorkerAction.RETRY, text)
        }
    }

    private fun workerText(error: Throwable, phase: Phase): String {
        val type: Class<*> = error.javaClass
        val bare = type == Transient::class.java || type == Rejected::class.java || type == NeedsHuman::class.java
        if (phase == Phase.SEND && bare) return error.message.orEmpty().ifEmpty { error.javaClass.simpleName }
        return "${error.javaClass.simpleName}: ${error.message.orEmpty()}"
    }

    /** 행 상태를 확정한 **뒤에** 부른다 — 받는 쪽 예외는 운영 로그에만 남는다. */
    fun workerReport(error: Throwable, outcome: Outcome, source: String) {
        if (error is KitConfigError) {
            configFailure("worker $source", error)
        } else if (outcome.alert) {
            ops.error("워커 {} 사람 확인 필요 — {}", source, outcome.error)
            robust(KitOpsAlert("worker $source", error))
        }
        if (outcome.security && error is KitException) robust(KitWorkerDenied(error, source))
    }

    private fun robust(event: Any) {
        try {
            publish(event)
        } catch (@Suppress("TooGenericExceptionCaught") e: Exception) {
            ops.error("사건 받는 쪽 예외({}): {}", event.javaClass.simpleName, e.message, e)
        }
    }
}
