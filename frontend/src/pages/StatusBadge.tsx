export function StatusBadge({ ok, label }: { ok: boolean | undefined; label: string }) {
  const state = ok === undefined ? "pending" : ok ? "ok" : "bad";
  return <span className={`badge badge-${state}`}>{label}</span>;
}
