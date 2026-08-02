import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Docker deploy only -- traces the minimal server + dependency set into
  // .next/standalone so the runtime image doesn't need a full node_modules
  // copy or "npm install" at container-run time. No effect on `next dev`.
  output: "standalone",
};

export default nextConfig;
