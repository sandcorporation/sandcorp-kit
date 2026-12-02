package kr.co.sandcorp.kit.perm

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.tenancy.TenantScoped

/** 시험 모델 — 담당자(`owner`)만 고칠 수 있는 문서. */
@Entity
@Table(name = "kit_testapp_doc")
class Doc(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 64, nullable = false) var owner: String = "",
) : TenantScoped()
