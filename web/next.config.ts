import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  images: {
    unoptimized: true,
  },
  experimental: {
    webpackMemoryOptimizations: true,
    cpus: 1,
  },
  webpack: (config) => {
    // Avoid webpack re-parsing prebuilt giant emscripten/WASM-adjacent bundles pulled by @deck.gl/geo-layers
    config.module = config.module ?? {};
    const existingNoParse = config.module.noParse;
    const h3NoParse = /h3-js/;
    if (!existingNoParse) {
      config.module.noParse = [h3NoParse];
    } else if (Array.isArray(existingNoParse)) {
      config.module.noParse = [...existingNoParse, h3NoParse];
    } else {
      config.module.noParse = [existingNoParse, h3NoParse];
    }
    return config;
  },
};

export default nextConfig;
