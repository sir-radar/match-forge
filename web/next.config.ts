import type { NextConfig } from "next";

const releaseCommit = process.env.NEXT_PUBLIC_MATCHFORGE_BUILD_SHA;
const parsedBuildCpus = Number.parseInt(process.env.MATCHFORGE_NEXT_BUILD_CPUS ?? "", 10);
const buildCpus = Number.isFinite(parsedBuildCpus) && parsedBuildCpus > 0 ? parsedBuildCpus : undefined;

const nextConfig: NextConfig = {
  agentRules: false,
  reactStrictMode: true,
  experimental: {
    webpackMemoryOptimizations: true,
    ...(buildCpus !== undefined && { cpus: buildCpus }),
  },
  ...(releaseCommit && { generateBuildId: async () => releaseCommit }),
};

export default nextConfig;
