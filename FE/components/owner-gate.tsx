"use client";

import { useAuth } from "@/components/auth-provider";
import { ErrorNotice } from "@/components/ui";
import { canAccessAi } from "@/lib/ai-navigation";

export function OwnerGate({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  if (loading) return <p>Đang kiểm tra quyền truy cập…</p>;
  if (!canAccessAi(user?.current_group?.role)) return <ErrorNotice message="Chỉ chủ nhóm mới có quyền truy cập trang này." />;
  return children;
}
