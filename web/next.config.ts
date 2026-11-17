import type { NextConfig } from "next";

const releaseCommit = process.env.NEXT_PUBLIC_MATCHFORGE_BUILD_SHA;

const nextConfig: NextConfig = {
  agentRules: false,
  reactStrictMode: true,
  ...(releaseCommit && { generateBuildId: async () => releaseCommit }),
};

export default nextConfig;
