package kr.co.sandcorp.kit.sheets

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.PermRules
import org.apache.poi.xssf.usermodel.XSSFWorkbook
import org.junit.jupiter.api.AfterEach
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.io.ByteArrayOutputStream
import java.time.Instant

const val UPDATE_PERSON = "student.update"

/** 시트 시험의 공통 틀 — 사례마다 되돌리는 트랜잭션, 고정 시계, 시험용 업무 표(수강생·수업). */
abstract class SheetsHarness {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var audit: AuditRecorder

    protected val start: Instant = Instant.parse("2026-03-02T00:00:00Z")

    /** 한 사례의 세계. */
    inner class World(val clock: FixedClock) {
        val perm = Perm(PermRules(), audit)
        val events = mutableListOf<String>()
        val service = ImportService(em, transactions, perm, audit, { name, job -> events += "$name:${job.id}" })
        lateinit var tenant: TenantRef

        /** 가져오기 실패 시험이 쓰는 갈고리 — 줄 저장 직전에 부른다. */
        var beforeSave: (Map<String, Any?>) -> Unit = {}

        /** 줄 저장이 끝까지 간 횟수. */
        var saves = 0

        val spec: SheetSpec<TestPerson> by lazy {
            SheetSpec(
                "people",
                ListSpec(em, TestPerson::class.java, fields = listOf("name", "phone", "email", "course__name"), search = listOf("name"), filters = mapOf("name" to listOf("exact")), sorts = listOf("name"), defaultSort = listOf("name")),
                columns = listOf(
                    Column("이름", "name", required = true, example = "가상 학생 1"),
                    Column("연락처", "phone", ColumnType.PHONE, required = true, example = "010-0000-0001"),
                    Column("이메일", "email", ColumnType.EMAIL, example = "a@example.com"),
                    Column("수업", "course__name", parse = ::courseByName, example = "수학 1반"),
                ),
                title = "수강생", keyFields = listOf("phone"), mode = SheetMode.UPSERT, writeScope = UPDATE_PERSON,
                saveRow = SaveRow { principal, values, existing -> importPerson(principal, values, existing) },
            )
        }

        fun courseByName(name: Any?): Any? = em.createQuery("select c from TestCourse c where c.name = :n", TestCourse::class.java).setParameter("n", name).resultList.firstOrNull()
            ?: throw CellError("not_found", "수업이 없다")

        private fun importPerson(principal: Principal, values: Map<String, Any?>, existing: TestPerson?) {
            perm.require(principal, UPDATE_PERSON)
            beforeSave(values)
            val person = existing ?: TestPerson()
            if ("name" in values) person.name = values["name"] as String
            if ("phone" in values) person.phone = values["phone"] as String
            if ("email" in values) person.email = values["email"] as String? ?: ""
            if ("course__name" in values) person.course = values["course__name"] as TestCourse?
            if (existing == null) em.persist(person)
            saves++
        }

        fun principal(vararg scopes: String, user: String = "u1"): Principal =
            Principal("kit:session", user, PrincipalKind.USER, Via.WEB, userId = user, tenantId = tenant.id, scopes = scopes.toSet(), display = user)

        val director: Principal get() = principal("sheets.import", UPDATE_PERSON, "student.read_contact")

        fun course(name: String): TestCourse = TestCourse(name = name).also { em.persist(it) }

        fun person(name: String, phone: String, email: String = "", course: TestCourse? = null): TestPerson =
            TestPerson(name = name, phone = phone, email = email, course = course).also { em.persist(it) }

        fun people(): Map<String, Triple<String, String, String?>> = em.createQuery("select p from TestPerson p", TestPerson::class.java).resultList
            .associate { it.phone to Triple(it.name, it.email, it.course?.name) }

        fun advanceMs(ms: Long) {
            clock.at = clock.at.plusMillis(ms)
        }

        fun flush() {
            em.flush()
            em.clear()
        }

        fun <T> inTenant(block: () -> T): T = TenantRuntime.with(tenant, block)

        /** 제목 줄 + 줄들 → xlsx. 값은 글자·수·null. */
        fun xlsx(rows: List<List<Any?>>, headers: List<String> = listOf("이름", "연락처", "이메일", "수업")): ByteArray {
            val book = XSSFWorkbook()
            val sheet = book.createSheet("s")
            (listOf(headers) + rows).forEachIndexed { r, values ->
                val row = sheet.createRow(r)
                values.forEachIndexed { c, v ->
                    when (v) {
                        null -> Unit
                        is Number -> row.createCell(c).setCellValue(v.toDouble())
                        else -> row.createCell(c).setCellValue(v.toString())
                    }
                }
            }
            return ByteArrayOutputStream().also { book.write(it) }.toByteArray().also { book.close() }
        }
    }

    /** 사례마다 새 세계 — 되돌리는 새 트랜잭션 안에서 시계를 멈추고 테넌트 하나를 만든다. */
    protected fun <T> world(block: World.() -> T): T = TransactionTemplate(transactions).apply { propagationBehavior = TransactionDefinition.PROPAGATION_REQUIRES_NEW }.execute { status ->
        status.setRollbackOnly()
        KitRuntime.testing = true
        TenantRuntime.multi = true
        KitClock.fixed(start) { clock ->
            KitTesting.unsealed {
                val world = World(clock)
                world.tenant = tenants.create("hanbit-${System.nanoTime()}", "한빛").ref()
                TenantRuntime.with(world.tenant) { world.block() }
            }
        }
    }!!

    @AfterEach
    fun cleanContext() = TenantRuntime.reset()
}
