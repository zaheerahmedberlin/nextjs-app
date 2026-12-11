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
    // Any hostname other than ours that is pointed at this server (found
    // 2026-12-11: baerching.de resolves to our IP and was served our whole
    // site over plain HTTP, so Umami recorded product clicks as
    // baerching.de/produkt/...) is sent to the canonical site instead of
    // being served a copy of it. Production only; localhost and the server's
    // own health checks are left alone.
    const foreignHostRedirect =
      process.env.NODE_ENV === "production"
        ? [
            {
              source: "/:path*",
              has: [{ type: "host", value: "(?!(www\\.preisgucken\\.de|preisgucken\\.de|localhost|127\\.0\\.0\\.1)(:\\d+)?$).*" }],
              destination: "https://www.preisgucken.de/:path*",
              permanent: true,
            },
          ]
        : [];
    return [
      ...foreignHostRedirect,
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
