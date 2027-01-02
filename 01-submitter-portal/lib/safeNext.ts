/**
 * Where to go after signing in. `next` comes from the address bar, so it may only
 * name a page of this site. Browsers read "/\evil.example" and "//evil.example" as
 * another site, and ignore tabs and line breaks inside an address.
 */
export function safeNext(next: unknown, fallback: string): string {
  if (typeof next !== 'string' || !/^\/(?![/\\])/.test(next) || /[\\\u0000-\u001f]/.test(next)) return fallback
  const here = 'http://this-site.invalid'
  try {
    const url = new URL(next, here)
    // "/x/..//evil.example" turns into "//evil.example" only here.
    if (url.origin !== here || url.pathname === '/' || url.pathname.startsWith('//')) return fallback
    return url.pathname + url.search + url.hash
  } catch {
    return fallback
  }
}
