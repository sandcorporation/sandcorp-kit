package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.audit.AuditTracking
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitRuntime
import org.junit.jupiter.api.extension.BeforeEachCallback
import org.junit.jupiter.api.extension.ExtensionContext
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.core.annotation.AnnotatedElementUtils
import org.springframework.test.context.junit.jupiter.SpringExtension

/**
 * 시험마다 정적 보관소(감사 기록기·추적 선언·시험 표지)를 이 시험의 컨텍스트 것으로 되돌린다. 컨텍스트는 캐시돼 재사용되는데 이 보관소는
 * 가장 나중에 시작한 컨텍스트 것이라, 시험 순서에 따라 앞 컨텍스트의 시험이 남의 기록기·추적 선언을 쓰게 된다.
 */
class KitGlobalsExtension : BeforeEachCallback {
    override fun beforeEach(context: ExtensionContext) {
        val type = context.testClass.orElse(null) ?: return
        if (!AnnotatedElementUtils.hasAnnotation(type, SpringBootTest::class.java)) return
        val app = SpringExtension.getApplicationContext(context)
        app.getBeanProvider(AuditRecorder::class.java).ifAvailable?.let { AuditRuntime.recorder = it }
        app.getBeanProvider(AuditTracking::class.java).ifAvailable?.let { AuditRuntime.tracking = it }
        app.getBeanProvider(KitProperties::class.java).ifAvailable?.let { KitRuntime.testing = it.testing }
    }
}
