import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  output: process.env.HEALTHGUARD_DOCKER_BUILD === "1" ? "standalone" : undefined,
};

export default nextConfig;

