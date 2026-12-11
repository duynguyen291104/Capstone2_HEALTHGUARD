import type { Metadata } from "next";
import { CareGroupsPage } from "@/components/care-groups-page";

export const metadata: Metadata = { title: "Nhóm chăm sóc" };

export default function Page() {
  return <CareGroupsPage />;
}
