const development = process.env.NODE_ENV !== 'production'

/** Sent with every page. Keep this block the same in Website, 01-submitter-portal and admin-dashboard. */
const securityHeaders = [
  {
    key: 'Content-Security-Policy',
    value: [
      "default-src 'self'",
      // Next.js needs eval and inline scripts only for hot reloading.
      `script-src 'self'${development ? " 'unsafe-eval' 'unsafe-inline'" : ''}`,
      "style-src 'self' 'unsafe-inline'",
      // Profile pictures may be any https image.
      "img-src 'self' data: blob: https:",
      "font-src 'self' data:",
      // The admin console streams from the coordinator, which has its own port or host.
      "connect-src 'self' ws: wss:",
      "object-src 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      "frame-ancestors 'none'",
    ].join('; '),
  },
  { key: 'X-Frame-Options', value: 'DENY' },
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'Referrer-Policy', value: 'same-origin' },
  { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()' },
]

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  async headers() {
    return [{ source: '/:path*', headers: securityHeaders }]
  },
}

module.exports = nextConfig
