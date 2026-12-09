import type { Metadata } from "next";
import { FallGuardChatPage } from "@/components/fallguard/chat-page";

export const metadata: Metadata = { title: "Hỏi FallGuard" };

export default function Page() {
  return <FallGuardChatPage />;
}
