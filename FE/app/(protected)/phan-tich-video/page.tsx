import type { Metadata } from "next";
import { FallVideoPage } from "@/components/fall-detection-page";

export const metadata: Metadata = { title: "Phân tích video AI" };

export default function Page() { return <FallVideoPage />; }
