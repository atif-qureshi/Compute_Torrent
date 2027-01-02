// The built web apps against a fake coordinator: node web_contract.mjs <app folder> [...]
// Needs `npm run build` in each folder first. tools/run_all_checks.ps1 does both.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createHash, createHmac } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import path from 'node:path'

const SECRET = 'fixture-session-secret'
const EXE = Buffer.alloc(300_000, 7)
const SHA = createHash('sha256').update(EXE).digest('hex')
const seen = []
let signed = true
const coordinator = http.createServer((req, res) => {
  const call = { method: req.method, url: req.url, headers: req.headers, bytes: 0, chunks: 0, firstAt: 0 }
  seen.push(call)
  const json = (status, body, headers = {}) => {
    res.writeHead(status, { 'Content-Type': 'application/json', ...headers })
    res.end(JSON.stringify(body))
  }
  req.on('data', (chunk) => { call.firstAt ||= Date.now(); call.bytes += chunk.length; call.chunks++ })
  req.on('end', () => {
    if (req.url === '/api/distributed/jobs') {
      if (req.headers['if-none-match'] === '"v1"') { res.writeHead(304, { ETag: '"v1"' }); return res.end() }
      return json(200, [{ id: 'a' }], { ETag: '"v1"', 'Cache-Control': 'private, no-cache' })
    }
    if (req.url === '/api/provider-update/manifest') {
      return json(200, { version: '2027.1.2-x', sha256: SHA, size: EXE.length, ...(signed ? { signed_release: { signature: 's' } } : {}) })
    }
    if (req.url === '/api/provider-update/download') {
      res.writeHead(200, { 'X-Update-SHA256': SHA, 'Content-Length': EXE.length }); return res.end(EXE)
    }
    return json(200, { ok: true })
  })
})
const listen = (server) => new Promise((done) => server.listen(0, '127.0.0.1', () => done(server.address().port)))
const freePort = async () => { const s = net.createServer(); const p = await listen(s); await new Promise((d) => s.close(d)); return p }
const sign = (text) => createHmac('sha256', SECRET).update(text).digest('hex')

function userCookie(role) {
  const body = Buffer.from(JSON.stringify({ jwt: 'the-jwt', user: { id: 'u', role }, exp: Date.now() + 1e6 })).toString('base64url')
  return `ct_session=v2.${body}.${sign(`v2.${body}`)}`
}

async function withApp(folder, api, run) {
  const port = await freePort()
  const child = spawn(process.execPath, [path.join(folder, 'node_modules/next/dist/bin/next'), 'start', '-H', '127.0.0.1', '-p', String(port)], {
    cwd: folder, stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, NODE_ENV: 'production', NEXT_TELEMETRY_DISABLED: '1', COMPUTETORRENT_ORCHESTRATOR_API_URL: api,
      COMPUTETORRENT_SESSION_SECRET: SECRET, COMPUTETORRENT_ADMIN_SESSION_SECRET: SECRET },
  })
  let output = ''
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (data) => { output += data })
  try {
    const base = `http://127.0.0.1:${port}`
    for (let i = 0; ; i++) {
      try { await fetch(base + '/login'); break } catch (error) {
        if (i > 150 || child.exitCode !== null) throw new Error(`The app did not start:\n${output}`)
        await new Promise((done) => setTimeout(done, 200))
      }
    }
    await run(base)
  } finally {
    child.kill()
  }
}

async function checkHeaders(base) {
  const page = await fetch(base + '/login')
  assert.equal(page.status, 200)
  const policy = page.headers.get('content-security-policy')
  assert.match(policy, /script-src 'self';/)
  assert.match(policy, /frame-ancestors 'none'/)
  assert.equal(page.headers.get('x-frame-options'), 'DENY')
  assert.equal(page.headers.get('x-content-type-options'), 'nosniff')
  assert.equal(page.headers.get('referrer-policy'), 'same-origin')
  assert.equal(page.headers.get('x-powered-by'), null)
  // The policy allows no inline program, so the pages must not contain one.
  const inline = [...(await page.text()).matchAll(/<script(?![^>]*\bsrc=)([^>]*)>/g)].filter(([, a]) => !/application\/json/.test(a))
  assert.deepEqual(inline, [])
}

async function checkPortal(base) {
  const cookie = userCookie('full_node')
  assert.equal((await fetch(base + '/api/ct/distributed/jobs')).status, 401)
  const list = await fetch(base + '/api/ct/distributed/jobs', { headers: { cookie } })
  assert.deepEqual([list.status, list.headers.get('etag'), await list.json()], [200, '"v1"', [{ id: 'a' }]])
  assert.equal(seen.at(-1).headers.authorization, 'Bearer the-jwt')
  const same = await fetch(base + '/api/ct/distributed/jobs', { headers: { cookie, 'If-None-Match': '"v1"' } })
  assert.deepEqual([same.status, await same.text()], [304, ''])
  const before = seen.length
  assert.equal((await fetch(base + '/api/ct/%2e%2e%2fdocs/%2e%2e', { headers: { cookie } })).status >= 400, true)
  assert.equal(seen.slice(before).some((call) => !call.url.startsWith('/api/')), false)

  const out = await fetch(base + '/api/session', { method: 'DELETE', headers: { cookie } })
  assert.match(out.headers.get('set-cookie'), /ct_session=;.*Max-Age=0/)
  const logout = seen.at(-1)
  assert.deepEqual([logout.method, logout.url, logout.headers.authorization], ['POST', '/api/auth/logout', 'Bearer the-jwt'])

  // An upload reaches the coordinator while the browser is still sending it.
  const size = 8 * 1024 * 1024, piece = Buffer.alloc(1024 * 1024)
  const sent = await new Promise((done, fail) => {
    const upload = http.request(base + '/api/models/upload', { method: 'POST', headers: {
      cookie, 'Content-Type': 'multipart/form-data; boundary=x', 'Content-Length': size } }, (res) => { res.resume(); res.on('end', () => done({ status: res.statusCode, lastAt })) })
    let lastAt = 0, left = 8
    const next = () => { lastAt = Date.now(); upload.write(piece); if (--left) setTimeout(next, 60); else upload.end() }
    upload.on('error', fail)
    next()
  })
  const upload = seen.at(-1)
  assert.deepEqual([sent.status, upload.url, upload.bytes, upload.headers['content-length']], [200, '/api/models', size, String(size)])
  assert.ok(upload.firstAt < sent.lastAt, 'the upload was collected before it was passed on')
  const tooBig = await new Promise((done, fail) => {
    const request = http.request(base + '/api/models/upload', { method: 'POST', headers: { cookie, 'Content-Length': 600 * 1024 * 1024 } }, (res) => { done(res.statusCode); request.destroy() })
    request.on('error', (error) => error.code === 'ECONNRESET' || fail(error))
    request.write('x')
  })
  assert.equal(tooBig, 413)

  signed = true
  const exe = await fetch(base + '/api/downloads/desktop', { headers: { cookie } })
  assert.equal(exe.status, 200)
  assert.match(exe.headers.get('content-disposition'), /ComputeTorrent_Seeder\.exe/)
  assert.equal(createHash('sha256').update(Buffer.from(await exe.arrayBuffer())).digest('hex'), SHA)
  assert.equal((await fetch(base + '/api/downloads/desktop', { headers: { cookie: userCookie('requester') } })).status, 403)
  signed = false
  assert.equal((await fetch(base + '/api/downloads/desktop', { headers: { cookie } })).status, 503)
}

async function checkSafeNext(folder) {
  const source = fs.readFileSync(path.join(folder, 'lib/safeNext.ts'), 'utf8').replace('next: unknown, fallback: string): string', 'next, fallback)')
  const { safeNext } = await import('data:text/javascript,' + encodeURIComponent(source))
  for (const bad of ['//evil.example', '/\\evil.example', '\\/evil.example', '/\t/evil.example', '/\n/evil.example', 'https://evil.example',
    'javascript:alert(1)', '/a\\..\\b', 'evil', '', '/', undefined, ['/a'], '/./', '/x/../..//evil.example/..']) {
    const target = safeNext(bad, '/home')
    assert.equal(new URL(target, 'http://here.example').origin, 'http://here.example', String(bad))
    assert.equal(/^\/[/\\]/.test(target), false, String(bad))
  }
  assert.equal(safeNext('//evil.example', '/home'), '/home')
  assert.equal(safeNext('/\\evil.example', '/home'), '/home')
  assert.equal(safeNext('/deployments?id=1#x', '/home'), '/deployments?id=1#x')
}

const api = `http://127.0.0.1:${await listen(coordinator)}/api`
for (const folder of process.argv.slice(2).map((name) => path.resolve(name))) {
  await checkSafeNext(folder)
  await withApp(folder, api, async (base) => {
    await checkHeaders(base)
    if (fs.existsSync(path.join(folder, 'pages/api/ct'))) await checkPortal(base)
  })
  console.log('ok', path.basename(folder))
}
coordinator.close()
process.exit(0)
