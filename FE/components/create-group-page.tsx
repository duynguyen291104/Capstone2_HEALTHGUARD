"use client";

import { UsersRound } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef } from "react";
import { useAuth } from "@/components/auth-provider";
import { Brand } from "@/components/brand";
import { GroupEntryForms } from "@/components/group-entry-forms";

export function CreateGroupPage() {
  const router = useRouter();
  const { user } = useAuth();
  const hasGroupOnEntry = useRef(Boolean(user?.current_group));

  useEffect(() => {
    if (hasGroupOnEntry.current) router.replace("/hom-nay");
  }, [router]);

  return (
    <main className="onboarding-page">
      <Brand href="/" />
      <section className="auth-card onboarding-card" aria-labelledby="create-group-title">
        <span className="onboarding-card__icon" aria-hidden="true"><UsersRound size={28} /></span>
        <div className="auth-heading">
          <h1 id="create-group-title">Bắt đầu chăm sóc</h1>
          <p>Tạo nhóm cho gia đình mình hoặc vào nhóm bằng mã phòng.</p>
        </div>
        {user?.current_group ? (
          <Link className="button button--primary button--full" href="/hom-nay">Mở nhóm chăm sóc</Link>
        ) : <GroupEntryForms onboarding />}
      </section>
    </main>
  );
}
