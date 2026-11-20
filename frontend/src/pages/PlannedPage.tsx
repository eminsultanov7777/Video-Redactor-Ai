export function PlannedPage({ title, milestone }: { title: string; milestone?: string }) {
  return (
    <section>
      <h1>{title}</h1>
      {milestone && <p className="muted">Not available yet. Planned for milestone {milestone}.</p>}
    </section>
  );
}
