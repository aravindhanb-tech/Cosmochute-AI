import type { NextConfig } from "next";

const apiTarget = process.env.BACKEND_INTERNAL_URL || "http://127.0.0.1:8010";

const nextConfig: NextConfig = {
  output: "standalone",
  // Long reads (large PDFs, multi-tool questions) can exceed the 30 s default proxy timeout.
  experimental: { proxyTimeout: 120_000 },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${apiTarget}/api/:path*` },
      { source: "/file/:path*", destination: `${apiTarget}/file/:path*` },
    ];
  },
};

export default nextConfig;
