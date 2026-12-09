"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AuthGate, useAuth } from "@/components/auth-provider";
import { Brand } from "@/components/brand";
import { Button, ErrorNotice, Field, Modal, PageHeader, SelectField } from "@/components/ui";
import { adminApi, authApi, getErrorMessage, type ManagedAccount } from "@/lib/api";
import styles from "./admin.module.css";

const roleLabels = { OWNER: "Chủ nhóm", CAREGIVER: "Người chăm sóc" };
type Action = { kind: "edit" | "status"; account: ManagedAccount };

function Accounts() {
  const { setUser } = useAuth();
  const router = useRouter();
  const [search, setSearch] = useState("");
  const [role, setRole] = useState("");
  const [page, setPage] = useState(1);
  const [version, setVersion] = useState(0);
  const [result, setResult] = useState<{total: number; items: ManagedAccount[]} | null>(null);
  const [error, setError] = useState("");
  const [action, setAction] = useState<Action | null>(null);
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      adminApi.list(search, role, page, controller.signal)
        .then(data => { if (!controller.signal.aborted) setResult(data); })
        .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    }, 120);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [search, role, page, version]);

  function resetList() {
    setError("");
    setResult(null);
  }

  function open(kind: Action["kind"], account: ManagedAccount) {
    setActionError("");
    setNotice("");
    setAction({kind, account});
  }

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!action || busy) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setActionError("");
    try {
      if (action.kind === "edit") {
        await adminApi.edit(action.account.id, String(form.get("name")).trim(), String(form.get("phone")).trim());
      } else {
        await adminApi.status(action.account.id, !action.account.is_active);
      }
      setNotice(`Đã cập nhật tài khoản ${action.account.email}.`);
      setAction(null);
      resetList();
      setVersion(v => v + 1);
    } catch (reason) { setActionError(getErrorMessage(reason)); }
    finally { setBusy(false); }
  }

  async function logout() {
    try { await authApi.logout(); setUser(null); router.replace("/dang-nhap"); }
    catch (reason) { setError(getErrorMessage(reason)); }
  }

  return <main className={styles.main}>
    <nav className={styles.bar}><Brand /><Button variant="secondary" onClick={logout}>Đăng xuất</Button></nav>
    <PageHeader title="Quản lý tài khoản" description="Quản trị viên hệ thống" />
    <section className={styles.panel}>
      <div className={styles.filters}>
        <Field label="Tìm tài khoản" maxLength={150} type="search" placeholder="Nhập tên hoặc email" value={search}
          onChange={e => { resetList(); setSearch(e.target.value); setPage(1); }} />
        <SelectField label="Vai trò trong nhóm" value={role} onChange={e => { resetList(); setRole(e.target.value); setPage(1); }}>
          <option value="">Tất cả tài khoản</option><option value="OWNER">Chủ nhóm</option><option value="CAREGIVER">Người chăm sóc</option>
        </SelectField>
      </div>
      {notice && <p role="status">{notice}</p>}
      {error && <><ErrorNotice message={error} /><Button onClick={() => { resetList(); setVersion(v => v + 1); }}>Tải lại</Button></>}
      {result ? <>
        <div className={styles.scroll}><table><caption>{result.total} tài khoản</caption>
          <thead><tr><th>Họ tên và email</th><th>Điện thoại</th><th>Vai trò</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
          <tbody>{result.items.map(a => <tr key={a.id}>
            <td><strong>{a.full_name}</strong><small>{a.email}</small></td><td>{a.phone || "—"}</td>
            <td>{a.roles.map(r => roleLabels[r]).join(", ") || "Chưa tham gia nhóm"}</td>
            <td>{a.is_active ? "Đang hoạt động" : "Đã khóa"}</td>
            <td><div className={styles.actions}><Button variant="secondary" onClick={() => open("edit", a)}>Sửa</Button>
              <Button variant="secondary" onClick={() => open("status", a)}>{a.is_active ? "Khóa" : "Mở khóa"}</Button></div></td>
          </tr>)}</tbody></table></div>
        {!result.items.length && <p>Không tìm thấy tài khoản phù hợp.</p>}
        {result.total > 25 && <div className={styles.actions}>
          <Button disabled={page === 1} onClick={() => { resetList(); setPage(page - 1); }}>Trang trước</Button>
          <span>Trang {page} / {Math.ceil(result.total / 25)}</span>
          <Button disabled={page * 25 >= result.total} onClick={() => { resetList(); setPage(page + 1); }}>Trang sau</Button>
        </div>}
      </> : !error && <p role="status">Đang tải tài khoản…</p>}
    </section>
    {action && <Modal title={action.kind === "edit" ? "Sửa thông tin tài khoản" : action.account.is_active ? "Khóa tài khoản" : "Mở khóa tài khoản"}
        description={action.account.email} dismissible={!busy} onClose={() => setAction(null)}>
      <form className="form-stack" onSubmit={save}>
        {actionError && <ErrorNotice message={actionError} />}
        {action.kind === "edit" ? <>
          <Field label="Họ tên" name="name" defaultValue={action.account.full_name} required maxLength={150} />
          <Field label="Điện thoại" name="phone" type="tel" defaultValue={action.account.phone ?? ""} maxLength={30} />
        </> : <p>{action.account.is_active ? "Các phiên đăng nhập của tài khoản này sẽ kết thúc." : "Người dùng sẽ có thể đăng nhập lại."}</p>}
        <div className={styles.actions}><Button type="button" variant="secondary" disabled={busy} onClick={() => setAction(null)}>Hủy</Button>
          <Button type="submit" loading={busy}>{action.kind === "edit" ? "Lưu thay đổi" : "Xác nhận"}</Button></div>
      </form>
    </Modal>}
  </main>;
}

export default function AdminPage() {
  const { user } = useAuth();
  return <AuthGate>{user?.system_role === "ADMIN" ? <Accounts /> :
    <main className="centered-page"><ErrorNotice message="Chỉ quản trị viên được truy cập trang này." /></main>}
  </AuthGate>;
}
