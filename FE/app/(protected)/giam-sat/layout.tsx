"use client";

import Link from "next/link";
import { Fragment, type ReactNode } from "react";
import { useAuth } from "@/components/auth-provider";
import { EmptyState } from "@/components/ui";

export default function FallGuardLayout({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  if (user?.current_group?.role === "OWNER") return <Fragment key={`${user.id}:${user.current_group.care_group_id}`}>{children}</Fragment>;

  return <EmptyState
    title="Giám sát té ngã"
    description="Chỉ chủ nhóm được mở chức năng giám sát té ngã."
    action={<Link className="button button--primary" href="/hom-nay">Về lịch hôm nay</Link>}
  />;
}
