export function Metric({ term, value, detail }: { term: string; value: string; detail?: string }) {
  return <div><dt>{term}</dt><dd>{value}</dd>{detail && <dd className="text-xs text-mf-muted">{detail}</dd>}</div>;
}
