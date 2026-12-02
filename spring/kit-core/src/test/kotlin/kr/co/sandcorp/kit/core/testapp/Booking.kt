package kr.co.sandcorp.kit.core.testapp

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.OneToMany
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.listing.ReadScope
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import java.time.Instant

/** 시험 모델 — 학원 예약(`spec/vectors/core/tenant-isolation.json`·`list-query.json` 의 학생·수업·예약). */
@Entity
@Table(name = "kit_testapp_student")
class Student(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 200, nullable = false) var name: String = "",
    @ReadScope("student.read_contact") @Column(length = 32, nullable = false) var phone: String = "",
    @Secret @Column(name = "access_code_hash", length = 64, nullable = false) var accessCodeHash: String = "",
) : TenantScoped()

@Entity
@Table(name = "kit_testapp_course")
class Course(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 200, nullable = false) var name: String = "",
    @ManyToOne @JoinColumn(name = "instructor_id") var instructor: Membership? = null,
) : TenantScoped() {
    @OneToMany(mappedBy = "course")
    @org.hibernate.annotations.Filter(name = kr.co.sandcorp.kit.core.tenancy.TENANT_FILTER)
    var bookings: MutableList<Booking> = mutableListOf()
}

@Entity
@Table(name = "kit_testapp_booking")
class Booking(
    @Id @Column(length = 26) var id: String = "",
    @ManyToOne(optional = false) @JoinColumn(name = "course_id") var course: Course? = null,
    @ManyToOne(optional = false) @JoinColumn(name = "student_id") var student: Student? = null,
    @Column(length = 16, nullable = false) var status: String = "requested",
    @Column(length = 200, nullable = false) var memo: String = "",
    @Column(name = "starts_at") var startsAt: Instant? = null,
) : TenantScoped()
