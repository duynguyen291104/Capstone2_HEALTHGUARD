"use client";

import {
  Activity,
  BellRing,
  CalendarClock,
  ChevronDown,
  ClipboardCheck,
  LogOut,
  Menu,
  Pill,
  Settings,
  UserRoundCog,
  UsersRound,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { authApi, getErrorMessage } from "@/lib/api";
import { useAuth } from "@/components/auth-provider";
import { Brand } from "@/components/brand";
import { ErrorNotice } from "@/components/ui";

const navItems = [
  { href: "/hom-nay", label: "Hôm nay", icon: ClipboardCheck },
  { href: "/giam-sat", label: "Giám sát té ngã", shortLabel: "Giám sát", icon: Activity, ownerOnly: true },
  { href: "/nguoi-duoc-cham-soc", label: "Người được chăm sóc", shortLabel: "Hồ sơ", icon: UsersRound },
  { href: "/nguoi-cham-soc", label: "Người chăm sóc", shortLabel: "Chăm sóc", icon: UserRoundCog, ownerOnly: true },
  { href: "/lich-thuoc", label: "Thuốc & lịch uống", shortLabel: "Lịch thuốc", icon: Pill },
  { href: "/thong-bao", label: "Kết nối thông báo", shortLabel: "Thông báo", icon: BellRing },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, setUser } = useAuth();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(false);
  const [fallMenuOpen, setFallMenuOpen] = useState(pathname.startsWith("/giam-sat"));
  const [profileOpen, setProfileOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const sidebarRef = useRef<HTMLElement>(null);
  const mobileMenuButtonRef = useRef<HTMLButtonElement>(null);
  const mobileCloseButtonRef = useRef<HTMLButtonElement>(null);
  const mobileMenuReturnFocusRef = useRef<HTMLElement | null>(null);
  const currentGroup = user?.current_group;
  const isOwner = currentGroup?.role === "OWNER";
  const visibleNav = navItems.filter((item) => !item.ownerOnly || isOwner);
  const mobileSidebarHidden = isMobile && !mobileOpen;

  useEffect(() => {
    const mediaQuery = window.matchMedia("(max-width: 860px)");

    function updateMobileState(event: MediaQueryList | MediaQueryListEvent) {
      setIsMobile(event.matches);
      if (!event.matches) setMobileOpen(false);
    }

    updateMobileState(mediaQuery);
    mediaQuery.addEventListener("change", updateMobileState);
    return () => mediaQuery.removeEventListener("change", updateMobileState);
  }, []);

  useEffect(() => {
    if (!isMobile || !mobileOpen) return;

    const sidebar = sidebarRef.current;
    const focusFrame = window.requestAnimationFrame(() => mobileCloseButtonRef.current?.focus());

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        setMobileOpen(false);
        return;
      }

      if (event.key !== "Tab" || !sidebar) return;

      const focusableElements = Array.from(
        sidebar.querySelectorAll<HTMLElement>(
          "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])",
        ),
      ).filter((element) => element.getClientRects().length > 0);

      if (focusableElements.length === 0) {
        event.preventDefault();
        sidebar.focus();
        return;
      }

      const firstElement = focusableElements[0];
      const lastElement = focusableElements[focusableElements.length - 1];
      const activeElement = document.activeElement;

      if (event.shiftKey && (activeElement === firstElement || !sidebar.contains(activeElement))) {
        event.preventDefault();
        lastElement.focus();
      } else if (!event.shiftKey && (activeElement === lastElement || !sidebar.contains(activeElement))) {
        event.preventDefault();
        firstElement.focus();
      }
    }

    document.addEventListener("keydown", handleKeyDown);

    return () => {
      window.cancelAnimationFrame(focusFrame);
      document.removeEventListener("keydown", handleKeyDown);
      const returnTarget = mobileMenuReturnFocusRef.current;
      if (returnTarget?.isConnected && returnTarget.getClientRects().length > 0) returnTarget.focus();
    };
  }, [isMobile, mobileOpen]);

  function openMobileMenu() {
    mobileMenuReturnFocusRef.current = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : mobileMenuButtonRef.current;
    setMobileOpen(true);
  }

  async function logout() {
    if (loggingOut) return;
    setLoggingOut(true);
    setLogoutError("");
    try {
      await authApi.logout();
      setUser(null);
      router.replace("/dang-nhap");
    } catch (caught) {
      setLogoutError(`Chưa đăng xuất được. ${getErrorMessage(caught)}`);
    } finally {
      setLoggingOut(false);
    }
  }

  return (
    <div className="app-frame">
      <aside
        ref={sidebarRef}
        id="mobile-navigation"
        className={`sidebar ${mobileOpen ? "sidebar--open" : ""}`}
        aria-label="Menu chính"
        aria-hidden={mobileSidebarHidden || undefined}
        inert={mobileSidebarHidden || undefined}
        tabIndex={-1}
      >
        <div className="sidebar__top">
          <Brand href="/hom-nay" />
          <button ref={mobileCloseButtonRef} className="icon-button sidebar__close" type="button" onClick={() => setMobileOpen(false)} aria-label="Đóng menu">
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <Link href="/nhom-cham-soc" className="group-pill" onClick={() => setMobileOpen(false)}
          aria-label={`Quản lý nhóm chăm sóc. Đang mở ${currentGroup?.care_group_name ?? ""}`}
          aria-current={pathname === "/nhom-cham-soc" ? "page" : undefined}>
          <span className="group-pill__icon"><CalendarClock size={18} aria-hidden="true" /></span>
          <span>
            <small>Nhóm chăm sóc</small>
            <strong>{currentGroup?.care_group_name}</strong>
          </span>
        </Link>
        <nav className="sidebar__nav" aria-label="Điều hướng chính">
          {visibleNav.map((item) => {
            const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
            const Icon = item.icon;
            if (item.href === "/giam-sat") {
              return (
                <div className="nav-group" key={item.href}>
                  <div className="nav-group__main">
                    <Link
                      href={item.href}
                      className={active ? "nav-link nav-link--active" : "nav-link"}
                      aria-current={pathname === item.href ? "page" : undefined}
                      onClick={() => { setFallMenuOpen(true); setMobileOpen(false); }}
                    >
                      <Icon size={20} aria-hidden="true" />
                      <span>{item.label}</span>
                    </Link>
                    <button
                      className="nav-group__toggle"
                      type="button"
                      aria-label={fallMenuOpen ? "Thu gọn chức năng giám sát té ngã" : "Mở chức năng giám sát té ngã"}
                      aria-expanded={fallMenuOpen}
                      aria-controls="fallguard-subnav"
                      onClick={() => setFallMenuOpen((open) => !open)}
                    >
                      <ChevronDown size={16} aria-hidden="true" />
                    </button>
                  </div>
                  {fallMenuOpen ? (
                    <div className="nav-submenu" id="fallguard-subnav" aria-label="Chức năng FallGuard">
                      {[
                        ["/giam-sat", "Tổng quan"],
                        ["/giam-sat/hoi-dap", "Hỏi FallGuard"],
                        ["/giam-sat/phan-tich", "Phân tích"],
                        ["/giam-sat/thiet-bi-tai-nha", "Thiết bị tại nhà"],
                      ].map(([href, label]) => {
                        const subActive = pathname === href;
                        return (
                          <Link
                            key={href}
                            href={href}
                            className={subActive ? "nav-submenu__link nav-submenu__link--active" : "nav-submenu__link"}
                            aria-current={subActive ? "page" : undefined}
                            onClick={() => setMobileOpen(false)}
                          >
                            {label}
                          </Link>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              );
            }
            return (
              <Link
                key={item.href}
                href={item.href}
                className={active ? "nav-link nav-link--active" : "nav-link"}
                aria-current={active ? "page" : undefined}
                onClick={() => { setFallMenuOpen(false); setMobileOpen(false); }}
              >
                <Icon size={20} aria-hidden="true" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>
        <div className="sidebar__support">
          <p>Lưu ý</p>
          <span>“Chưa xác nhận” không có nghĩa là đã bỏ thuốc. Hãy kiểm tra trực tiếp khi cần.</span>
        </div>
      </aside>

      {mobileOpen ? <button className="mobile-overlay" aria-label="Đóng menu" tabIndex={-1} onClick={() => setMobileOpen(false)} /> : null}

      <div className="app-main" aria-hidden={isMobile && mobileOpen || undefined} inert={isMobile && mobileOpen || undefined}>
        <header className="topbar">
          <button
            ref={mobileMenuButtonRef}
            className="icon-button topbar__menu"
            type="button"
            onClick={openMobileMenu}
            aria-label="Mở menu"
            aria-controls="mobile-navigation"
            aria-expanded={mobileOpen}
          >
            <Menu size={21} aria-hidden="true" />
          </button>
          <div className="topbar__mobile-brand"><Brand href="/hom-nay" /></div>
          <div className="profile-menu">
            <Link href="/cai-dat" className="icon-button" aria-label="Cài đặt tài khoản" title="Cài đặt tài khoản" onClick={() => setProfileOpen(false)}>
              <Settings size={21} aria-hidden="true" />
            </Link>
            <button className="profile-button" type="button" aria-expanded={profileOpen} onClick={() => setProfileOpen((value) => !value)}>
              <span className="avatar">{user?.full_name.trim().charAt(0).toUpperCase()}</span>
              <span className="profile-button__text">
                <strong>{user?.full_name}</strong>
                <small>{isOwner ? "Chủ nhóm" : "Người chăm sóc"}</small>
              </span>
              <ChevronDown size={16} aria-hidden="true" />
            </button>
            {profileOpen ? (
              <div className="profile-popover">
                <p>{user?.email}</p>
                <Link className="profile-settings-link" href="/cai-dat" onClick={() => setProfileOpen(false)}>
                  <Settings size={17} aria-hidden="true" /> Cài đặt tài khoản
                </Link>
                <button type="button" disabled={loggingOut} onClick={logout}>
                  <LogOut size={17} aria-hidden="true" /> {loggingOut ? "Đang đăng xuất…" : "Đăng xuất"}
                </button>
              </div>
            ) : null}
          </div>
        </header>
        <main
          className={`content ${isOwner && pathname.startsWith("/giam-sat") ? "content--fall-monitor" : ""}`}
          key={`${user?.id}:${currentGroup?.care_group_id}`}
        >
          {logoutError && <ErrorNotice message={logoutError} />}
          {children}
        </main>
      </div>

      <nav
        className="bottom-nav"
        aria-label="Điều hướng trên điện thoại"
        aria-hidden={isMobile && mobileOpen || undefined}
        inert={isMobile && mobileOpen || undefined}
      >
        {visibleNav.map((item) => {
          const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
          const Icon = item.icon;
          return (
            <Link key={item.href} href={item.href} aria-current={active ? "page" : undefined} className={active ? "bottom-nav__link bottom-nav__link--active" : "bottom-nav__link"}>
              <Icon size={19} aria-hidden="true" />
              <span>{item.shortLabel ?? item.label}</span>
            </Link>
          );
        })}
      </nav>
    </div>
  );
}
