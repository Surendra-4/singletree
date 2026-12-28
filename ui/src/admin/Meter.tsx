/** How much of a limit is used, as a thin bar. It is drawn only: the words beside it say it. */
export function Meter({
  value,
  max,
  level,
}: {
  value: number;
  max: number;
  /** A limit that is near or reached, which the words say too. */
  level?: "near" | "full" | undefined;
}) {
  return (
    <div className="meter" aria-hidden="true" data-level={level}>
      <span style={{ width: `${Math.min(100, (value / max) * 100)}%` }} />
    </div>
  );
}
