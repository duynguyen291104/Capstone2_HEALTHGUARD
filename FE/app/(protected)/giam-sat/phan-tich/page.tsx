import type { Metadata } from "next";
import { FallGuardAnalyticsPage } from "@/components/fallguard/analytics-page";

export const metadata: Metadata = { title: "Phân tích té ngã" };

export default function Page() {
  return <FallGuardAnalyticsPage />;
}
