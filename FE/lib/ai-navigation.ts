export const AI_SECTIONS = [
  { href: "/giam-sat-te-nga", label: "Tổng quan", upstream: "/" },
  { href: "/giam-sat-te-nga/hoi-fallguard", label: "Hỏi FallGuard", upstream: "/ask" },
  { href: "/giam-sat-te-nga/phan-tich", label: "Phân tích", upstream: "/analytics" },
  { href: "/giam-sat-te-nga/thiet-bi-tai-nha", label: "Thiết bị tại nhà", upstream: "/home" },
] as const;

export function canAccessAi(role: string | undefined): boolean {
  return role === "OWNER";
}
