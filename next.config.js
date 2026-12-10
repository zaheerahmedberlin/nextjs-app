// next.config.js
// Basic Next.js config — no changes needed from defaults for this project.
/** @type {import('next').NextConfig} */
const nextConfig = {
  // The deploy builds into a SEPARATE directory (NEXT_DIST_DIR=.next-build) and
  // swaps it in with a restart, so the running site never loses the files its
  // pages point to while a build is in progress (see scripts/deploy.sh).
  distDir: process.env.NEXT_DIST_DIR || ".next",
  experimental: {
    serverComponentsExternalPackages: ["fluent-ffmpeg", "ffmpeg-static", "sharp"],
  },
  async redirects() {
    return [
      {
        source: "/:path*",
        has: [{ type: "host", value: "preisgucken.de" }],
        destination: "https://www.preisgucken.de/:path*",
        permanent: true,
      },
    ];
  },
};

module.exports = nextConfig;
