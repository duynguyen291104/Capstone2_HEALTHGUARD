import { notFound } from "next/navigation";
import { OwnerGate } from "@/components/owner-gate";
import { FallGuardPortal } from "@/components/fallguard-portal";
import { AI_SECTIONS } from "@/lib/ai-navigation";

export default async function Page({ params }: { params: Promise<{ section?: string[] }> }) {
  const { section = [] } = await params;
  const path = `/giam-sat-te-nga${section.length ? `/${section.join("/")}` : ""}`;
  const page = AI_SECTIONS.find((item) => item.href === path);
  if (!page) notFound();
  return <OwnerGate><FallGuardPortal section={page.upstream} title={page.label} /></OwnerGate>;
}
