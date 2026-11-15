import { SectionLoading } from "@/components/resolution/section-state";

export function AdminRouteLoading({ title }: { title: string }) {
  return <div className="page" data-admin-loading>
    <header className="page-heading"><div><h1>{title}</h1></div></header>
    <SectionLoading label={`Loading ${title}…`} />
  </div>;
}
