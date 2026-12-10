"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/components/auth-provider";
import { Button, ErrorNotice, Field } from "@/components/ui";
import { ApiError, careApi, getErrorMessage } from "@/lib/api";

export function GroupEntryForms({ onboarding = false }: { onboarding?: boolean }) {
  const router = useRouter();
  const { user, refresh } = useAuth();
  const [pending, setPending] = useState<"create" | "join" | null>(null);
  const [error, setError] = useState("");
  const canCreate = !user?.groups.some((group) => group.role === "OWNER");

  async function submit(event: FormEvent<HTMLFormElement>, action: "create" | "join") {
    event.preventDefault();
    if (pending) return;

    const form = new FormData(event.currentTarget);
    const name = String(form.get("group_name") ?? "").trim();
    const code = String(form.get("room_code") ?? "").trim();
    const password = String(form.get("room_password") ?? "");
    setError("");
    if (action === "create" && !name) {
      setError("Vui lòng nhập tên nhóm gia đình.");
      return;
    }

    setPending(action);
    try {
      const group = action === "create"
        ? await careApi.createGroup(name)
        : await careApi.joinRoom(code, password || undefined);
      await refresh(group.id);
      router.replace(action === "create" ? "/nguoi-duoc-cham-soc?welcome=1" : "/hom-nay");
    } catch (caught) {
      setError(getErrorMessage(caught));
      if (caught instanceof ApiError && ["NETWORK_ERROR", "GROUP_ALREADY_EXISTS", "ALREADY_A_MEMBER"].includes(caught.code)) {
        await refresh().catch(() => {});
      }
    } finally {
      setPending(null);
    }
  }

  return <div className={onboarding ? "form-stack" : "settings-stack"}>
    {error && <ErrorNotice message={error} />}
    {canCreate && <section className={onboarding ? undefined : "settings-card"}>
      {!onboarding && <h2>Tạo nhóm gia đình</h2>}
      <form className="form-stack" onSubmit={(event) => void submit(event, "create")}>
        <Field label="Tên nhóm gia đình" name="group_name" placeholder="Ví dụ: Gia đình anh An"
          required maxLength={150} disabled={pending !== null} />
        <Button type="submit" loading={pending === "create"} disabled={pending === "join"}>
          Tạo nhóm gia đình
        </Button>
      </form>
    </section>}
    {onboarding && <hr />}
    <section className={onboarding ? undefined : "settings-card"}>
      <h2>Tham gia bằng mã phòng</h2>
      <form className="form-stack" onSubmit={(event) => void submit(event, "join")}>
        <Field label="Mã phòng" name="room_code" required minLength={32} maxLength={100}
          autoComplete="off" disabled={pending !== null} />
        <Field label="Mật khẩu phòng (nếu có)" name="room_password" type="password" autoComplete="off"
          minLength={10} maxLength={128} disabled={pending !== null} />
        <Button type="submit" variant="secondary" loading={pending === "join"} disabled={pending === "create"}>
          Tham gia nhóm
        </Button>
      </form>
    </section>
  </div>;
}
