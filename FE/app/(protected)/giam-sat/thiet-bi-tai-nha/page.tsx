import type { Metadata } from "next";
import { FallGuardHomeDevicePage } from "@/components/fallguard/home-device-page";

export const metadata: Metadata = { title: "Thiết bị tại nhà" };

export default function Page() {
  return <FallGuardHomeDevicePage />;
}
