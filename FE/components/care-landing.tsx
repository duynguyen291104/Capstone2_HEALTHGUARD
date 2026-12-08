"use client";

import { Camera } from "lucide-react";
import { useAuth } from "@/components/auth-provider";

export function CareLandingDescription() {
  const { user, loading } = useAuth();
  const caregiver = user?.current_group?.role === "CAREGIVER";
  return <p>{loading || caregiver ? "Theo dõi lịch thuốc và chia sẻ công việc chăm sóc trong cùng một nơi." : "Theo dõi lịch thuốc, chia sẻ công việc với người chăm sóc và mở công cụ hỗ trợ giám sát té ngã."}</p>;
}

export function CareLandingMonitoring() {
  const { user, loading } = useAuth();
  if (loading || user?.current_group?.role === "CAREGIVER") return null;
  return <article><span className="feature-icon feature-icon--peach"><Camera size={22} aria-hidden="true" /></span><h2>Giám sát té ngã</h2><p>Chủ nhóm sử dụng FallGuard để theo dõi, xem phân tích và xử lý cảnh báo theo hồ sơ.</p></article>;
}
