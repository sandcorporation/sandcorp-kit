export function EmptyPage({ title }: { title: string }) {
  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-lg font-semibold">{title}</h1>
      <div className="rounded-kit bg-kit-surface p-6 text-kit-muted shadow-kit">
        아직 데이터가 없습니다
      </div>
    </section>
  );
}
