import type { Metadata } from "next";
import { FallGuardOverviewPage } from "@/components/fallguard/overview-page";

export const metadata: Metadata = { title: "Giám sát té ngã" };

export default function Page() {
  return <FallGuardOverviewPage />;
}
