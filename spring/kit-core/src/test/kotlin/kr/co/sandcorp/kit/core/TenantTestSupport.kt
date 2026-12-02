package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.tenancy.TENANT_FILTER
import kr.co.sandcorp.kit.core.testapp.Booking
import kr.co.sandcorp.kit.core.testapp.Course
import kr.co.sandcorp.kit.core.testapp.Student
import org.hibernate.Session
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate

/** 예외 사슬에서 키트 오류를 찾는다 — Hibernate·Spring 이 감싼 것도 푼다. */
fun kitError(error: Throwable): KitException? {
    var current: Throwable? = error
    val seen = mutableSetOf<Throwable>()
    while (current != null && seen.add(current)) {
        if (current is KitException) return current
        current = current.cause
    }
    return null
}

/** 시험 사이에 시험 앱 표(테넌트·멤버십 포함)를 비운다 — 필터를 끄고 지운다. */
fun clearTenantData(em: EntityManager, transactions: PlatformTransactionManager) {
    TransactionTemplate(transactions).executeWithoutResult {
        em.unwrap(Session::class.java).disableFilter(TENANT_FILTER)
        listOf(Booking::class, Course::class, Student::class).forEach { em.createQuery("delete from ${it.simpleName}").executeUpdate() }
    }
}
