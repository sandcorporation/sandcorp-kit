"use client";

import { ExportButton, hasScope, ImportWizard } from "@sandcorp-kit/ui";
import { kit, useMe } from "@/lib/kit";

export default function StudentsPage() {
  const me = useMe();
  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold">수강생</h1>
        {hasScope(me.scopes, "student.update") ? (
          <ExportButton
            client={kit}
            path="/api/students/template.xlsx"
            query={{}}
            label="양식 내려받기"
          />
        ) : null}
      </div>
      {hasScope(me.scopes, "sheets.import") ? (
        <ImportWizard client={kit} spec="students" title="수강생 일괄 등록" />
      ) : (
        <p className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
          일괄 등록 권한이 없습니다
        </p>
      )}
    </section>
  );
}
