import type { NextConfig } from "next";

const fallguardInternalUrl = (
  process.env.FALLGUARD_INTERNAL_URL
  ?? process.env.NEXT_PUBLIC_FALLGUARD_URL
  ?? "http://127.0.0.1:8002"
).replace(/\/$/, "");

const nextConfig: NextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  output: process.env.HEALTHGUARD_DOCKER_BUILD === "1" ? "standalone" : undefined,
  async rewrites() {
    return [
      {
        source: "/api/fallguard/:path*",
        destination: `${fallguardInternalUrl}/:path*`,
      },
    ];
  },
};

export default nextConfig;

