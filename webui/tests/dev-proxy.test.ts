import { existsSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { afterEach, expect, it, vi } from 'vitest'
import { runAgent } from '../src/lib/agent'
import { PlanExecutor } from '../src/lib/commands'
import { readConfig, requestDecision } from '../src/lib/translator'
import { decision, finalDecision, fixtureGateway } from './agent-fixtures'

const cleanup: (() => Promise<void> | void)[] = []
afterEach(async () => { for (const close of cleanup.splice(0).reverse()) await close() })

async function listen(handler: (req: IncomingMessage, res: ServerResponse) => void) {
  const server = createServer(handler)
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  cleanup.push(() => new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()) }))
  return `http://127.0.0.1:${(server.address() as { port: number }).port}`
}

async function proxy(upstream: string, patch = {}) {
  const modulePath = new URL('../dev-proxy.mjs', import.meta.url)
  expect(existsSync(modulePath), 'server-only development proxy is missing').toBe(true)
  const createAiMiddleware = (await import(/* @vite-ignore */ modulePath.href)).default
  const directory = mkdtempSync(join(tmpdir(), 'rc-webui-ai-'))
  cleanup.push(() => rmSync(directory, { recursive: true }))
  const path = join(directory, 'config.json')
  writeFileSync(path, JSON.stringify({ endpoint: upstream + '/no-cors?version=1', model: 'fixture',
    api_key: 'server-private-canary', timeout_s: 1, ...patch }), { mode: 0o600 })
  const handler = createAiMiddleware(path)
  return await listen((req, res) => handler(req, res, () => { res.writeHead(404); res.end() }))
}

it('sanitizes config and proxies a no-CORS API with server-owned target and key', async () => {
  const calls: unknown[] = []
  const upstream = await listen(async (req, res) => {
    let body = ''; for await (const chunk of req) body += chunk
    calls.push({ path: req.url, auth: req.headers.authorization, origin: req.headers.origin, cookie: req.headers.cookie,
      body: JSON.parse(body) })
    res.setHeader('Content-Type', 'application/json')
    res.end('{"ok":true}')
  })
  const origin = await proxy(upstream)
  const publicConfig = await (await fetch(origin + '/config.json?raw')).text()
  expect(JSON.parse(publicConfig)).toEqual({ llm: true, enabled: true, model: 'fixture', timeout_s: 1, effort: null })
  expect(publicConfig).not.toContain(upstream)
  expect(publicConfig).not.toContain('canary')
  const response = await fetch(origin + '/ai/chat/completions?target=http://ignored.invalid', {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer browser-key',
      Origin: origin, Cookie: 'browser-cookie=private' }, body: '{"model":"fixture"}',
  })
  expect(await response.json()).toEqual({ ok: true })
  expect(calls).toEqual([{ path: '/no-cors?version=1', auth: 'Bearer server-private-canary',
    origin: undefined, cookie: undefined, body: { model: 'fixture' } }])
})

it.each(['openai', 'gemini', 'compatible'])('runs Sage tool and camera turns through the %s text proxy', async provider => {
  const official = provider !== 'compatible'
  const gemini = provider === 'gemini'
  const model = gemini ? 'gemini-4-neon' : official ? 'gpt-5.4-mini' : 'deepseek-fixture'
  const endpoint = gemini ? 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
    : official ? 'https://api.openai.com/v1/chat/completions' : 'https://compatible.example/v1/chat/completions'
  const origin = await proxy('', { provider, model, endpoint: official ? '' : endpoint, api_key: official ? '' : 'compatible-key',
    openai_api_key: 'openai-key', gemini_api_key: 'gemini-key' })
  const localFetch = globalThis.fetch
  const image = 'data:image/jpeg;base64,/9j/2Q=='
  const cameraFrames = vi.fn(async () => [{ camera: 'head' as const, url: image }])
  const gateway = { ...fixtureGateway(), cameraFrames }
  const calls = [decision('status'), finalDecision, finalDecision]
  let round = 0
  const upstream = vi.fn(async (url, init) => {
    expect(url).toBe(endpoint)
    expect(init.headers.Authorization).toBe('Bearer ' + (gemini ? 'gemini-key' : official ? 'openai-key' : 'compatible-key'))
    const body = JSON.parse(init.body.toString())
    expect(body).toMatchObject({ model, stream: true })
    if (gemini) expect(body.response_format).toEqual({ type: 'json_object' })
    expect(body.messages[0].content).toContain('你叫 Sage')
    expect(JSON.parse(body.messages[1].content).capabilities.tools).toEqual(expect.arrayContaining([expect.objectContaining({ name: 'status' })]))
    if (round < 2) expect(body.messages[2].content).toBe('查询当前状态')
    else expect(body.messages[2].content).toContainEqual({ type: 'image_url', image_url: { url: image } })
    if (round === 1) expect(JSON.parse(body.messages.at(-1).content)).toMatchObject({ kind: 'tool_result_data', result: { state: 'paused' } })
    const choice = calls[round++]
    const chunks = [{ delta: { role: 'assistant', content: '' }, finish_reason: null },
      { delta: { content: JSON.stringify(choice) }, finish_reason: null }, { delta: {}, finish_reason: 'stop' }]
    return new Response(chunks.map(chunk => 'data: ' + JSON.stringify({ object: 'chat.completion.chunk', choices: [{ index: 0, ...chunk }] })
      + '\n\n').join('') + 'data: [DONE]\n\n', { headers: { 'Content-Type': 'text/event-stream' } })
  })
  vi.stubGlobal('fetch', upstream)
  try {
    const config = readConfig(await (await localFetch(origin + '/config.json')).json())
    const run = (input: string) => runAgent({ config, input, gateway, executor: new PlanExecutor(gateway), history: [],
      decide: (cfg, prompt, options) => requestDecision(cfg, prompt, { ...options, fetcher: (path, init) => localFetch(origin + path, init) }) })
    expect(await run('查询当前状态')).toMatchObject({ executed: 1, message: finalDecision.message })
    expect(cameraFrames).not.toHaveBeenCalled()
    expect(await run('看看头部相机画面')).toMatchObject({ executed: 0, message: finalDecision.message })
    expect(cameraFrames).toHaveBeenCalledTimes(1)
    expect(upstream).toHaveBeenCalledTimes(3)
  } finally { vi.unstubAllGlobals() }
})

it('blocks cross-origin requests, wrong methods and unconfigured AI before calling upstream', async () => {
  let calls = 0
  const upstream = await listen((_req, res) => { calls++; res.end('{}') })
  const origin = await proxy(upstream)
  expect((await fetch(origin + '/ai/chat/completions')).status).toBe(405)
  expect((await fetch(origin + '/ai/chat/completions', { method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: 'https://untrusted.invalid' }, body: '{}' })).status).toBe(403)
  expect((await fetch(origin + '/ai/chat/completions', { method: 'POST', body: '{}' })).status).toBe(415)
  const disabled = await proxy(upstream, { endpoint: '', model: '' })
  expect((await (await fetch(disabled + '/config.json')).json()).enabled).toBe(false)
  expect((await fetch(disabled + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).status).toBe(503)
  expect(calls).toBe(0)
  const direct = await proxy(upstream, { llm: false })
  expect((await fetch(direct + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).status).toBe(503)
  expect(calls).toBe(0)
})

it.each([401, 418, 429, 302, 500])('does not expose upstream error data or follow redirects (%s)', async status => {
  let calls = 0
  const upstream = await listen((_req, res) => {
    calls++; res.writeHead(status, { Location: 'https://private.example/private-canary', 'Set-Cookie': 'key=private-canary' })
    res.end('server-private-canary')
  })
  const origin = await proxy(upstream)
  const response = await fetch(origin + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  expect(response.status).toBe(status === 302 ? 502 : status)
  expect(response.headers.has('location')).toBe(false)
  expect(response.headers.has('set-cookie')).toBe(false)
  expect(await response.text()).not.toContain('private-canary')
  expect(calls).toBe(1)
})

it('bounds slow requests without retries', async () => {
  let calls = 0
  const upstream = await listen((_req, _res) => { calls++ })
  const origin = await proxy(upstream, { timeout_s: .05 })
  const response = await fetch(origin + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  expect(response.status).toBe(504)
  expect(calls).toBe(1)
})

it('forwards the first SSE chunk before upstream completion without exposing headers', async () => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const upstream = await listen(async (_req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Set-Cookie': 'private-canary' })
    res.write('data: {"choices":[]}\n\n')
    await gate
    res.end('data: [DONE]\n\n')
  })
  const origin = await proxy(upstream)
  try {
    const response = await fetch(origin + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"stream":true}' })
    expect(response.headers.get('content-type')).toContain('text/event-stream')
    expect(response.headers.has('set-cookie')).toBe(false)
    const reader = response.body!.getReader()
    expect(new TextDecoder().decode((await reader.read()).value)).toBe('data: {"choices":[]}\n\n')
    release()
    expect(new TextDecoder().decode((await reader.read()).value)).toBe('data: [DONE]\n\n')
    expect((await reader.read()).done).toBe(true)
  } finally { release() }
})

it('terminates an already-started stream on timeout instead of appending JSON or retrying', async () => {
  let calls = 0
  const upstream = await listen((_req, res) => {
    calls++
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    res.write(': heartbeat\n\n')
  })
  const origin = await proxy(upstream, { timeout_s: .1 })
  const response = await fetch(origin + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  expect(response.status).toBe(200)
  const reader = response.body!.getReader()
  expect(new TextDecoder().decode((await reader.read()).value)).toBe(': heartbeat\n\n')
  await expect(reader.read()).rejects.toThrow()
  expect(calls).toBe(1)
})

it('cancels upstream when a streaming browser disconnects', async () => {
  let closed!: () => void
  const close = new Promise<void>(resolve => { closed = resolve })
  const upstream = await listen((_req, res) => {
    res.once('close', closed)
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    res.write(': ready\n\n')
  })
  const origin = await proxy(upstream)
  const response = await fetch(origin + '/ai/chat/completions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  const reader = response.body!.getReader()
  await reader.read()
  await reader.cancel()
  await close
})

it('forwards visual chat requests above the text budget without expanding the Live handshake limit', async () => {
  const image = 'data:image/jpeg;base64,' + 'A'.repeat(300 * 1024)
  const upstream = await listen(async (req, res) => {
    const body = []
    for await (const chunk of req) body.push(chunk)
    const value = JSON.parse(Buffer.concat(body).toString())
    res.end(JSON.stringify({ received: value.messages[0].content[0].image_url.url === image }))
  })
  const origin = await proxy(upstream, { live: true, openai_api_key: 'local-only' })
  const init = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
    messages: [{ role: 'user', content: [{ type: 'image_url', image_url: { url: image } }] }],
  }) }
  expect(await (await fetch(origin + '/ai/chat/completions', init)).json()).toEqual({ received: true })
  expect((await fetch(origin + '/ai/live/session', init)).status).toBe(413)
})

it('creates Live sessions using only the supplied SDP and a dedicated server key', async () => {
  const localFetch = globalThis.fetch
  const key = 'live-test-only'
  const upstream = vi.fn(async (url, options) => {
    expect(url).toBe('https://api.openai.com/v1/live/sessions')
    expect(options.headers.Authorization).toBe('Bearer ' + key)
    const { session, transport } = JSON.parse(options.body.toString())
    expect(session.model).toBe('gpt-live-1.1')
    expect(session.audio.output.voice).toBe('cedar')
    expect(session.instructions).toContain('实际执行只提交英文任务文本')
    expect(session.delegation.responses.instructions).toContain('实际执行只提交英文任务文本')
    for (const instructions of [session.instructions, session.delegation.responses.instructions]) {
      expect(instructions).toContain('你叫 Sage')
      expect(instructions).toContain('robot-control-compose')
      expect(instructions).toContain('connector')
      expect(instructions).toContain('robot_status')
    }
    expect(session.delegation.responses.tools.map((t: { name: string }) => t.name)).toEqual(expect.arrayContaining(['mcp_catalog', 'mcp_call', 'camera_snapshot']))
    expect(transport).toEqual({ type: 'webrtc', sdp: 'v=0\r\nlocal' })
    return Response.json({ session: { id: 'offline' }, transport: { type: 'webrtc', sdp: 'answer' } }, { status: 201 })
  })
  vi.stubGlobal('fetch', upstream)
  try {
    const origin = await proxy('https://unrelated.example', { live: true, llm: false, openai_api_key: key })
    const request = (body: unknown, requestOrigin = origin) => localFetch(origin + '/ai/live/session', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Origin: requestOrigin }, body: JSON.stringify(body),
    })
    expect((await request({ sdp: 'v=0\r\nlocal', session: {} })).status).toBe(400)
    expect((await request({ sdp: 'v=0\r\nlocal' }, 'https://unrelated.example')).status).toBe(403)
    expect((await request({ sdp: 'v=0\r\nlocal', voice: 'Puck' })).status).toBe(400)
    const response = await request({ sdp: 'v=0\r\nlocal', voice: 'cedar' })
    expect(response.status).toBe(201)
    expect(await response.json()).toMatchObject({ session: { id: 'offline' } })
    expect(upstream).toHaveBeenCalledTimes(1)
  } finally { vi.unstubAllGlobals() }
})

it('provisions constrained Gemini calls and proxies only the preset catalog and fixed Neon model', async () => {
  const origin = await proxy('', { llm: false, live: ['openai', 'gemini'], endpoint: '',
    gemini_api_key: 'private-gemini-key', openai_api_key: 'private-openai-key' })
  const localFetch = globalThis.fetch
  const google = vi.fn(async (url: string, init: RequestInit) => {
    expect(init.headers).toMatchObject({ 'x-goog-api-key': 'private-gemini-key' })
    expect(init.headers).not.toHaveProperty('Authorization')
    if (url.endsWith('/auth_tokens')) {
      expect(JSON.parse(String(init.body))).toMatchObject({ uses: 1, bidiGenerateContentSetup: {
        model: 'models/gemini-4-live', generationConfig: { speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: 'Kore' } } } },
        tools: [{ functionDeclarations: [{ name: 'delegate', behavior: 'NON_BLOCKING' }] }],
      } })
      return Response.json({ name: 'auth_tokens/mock', internal: 'hidden' })
    }
    if (url.includes('/voices?')) {
      expect(url).toContain('type=prebuilt&page_size=100&page_token=next%2B')
      expect(init.method).toBe('GET')
      return Response.json({ voices: [{ type: 'prebuilt', id: 'Kore' }, { type: 'replicated', id: 'private' }], next_page_token: 'more' })
    }
    expect(url).toMatch(/\/models\/gemini-4-neon:generateContent$/)
    expect(JSON.parse(String(init.body)).tools[0].functionDeclarations).toContainEqual(expect.objectContaining({ name: 'robot_status' }))
    return Response.json({ candidates: [] })
  })
  vi.stubGlobal('fetch', google)
  try {
    const post = (action: string, value: unknown) => localFetch(origin + '/ai/live/gemini/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
    })
    const config = await (await localFetch(origin + '/config.json')).json()
    expect(readConfig(config).live_providers).toEqual(['openai', 'gemini'])
    expect(JSON.stringify(config)).not.toContain('private-')
    expect((await post('session', { voice: 'Kore', setup: {} })).status).toBe(400)
    expect(await (await post('session', { voice: 'Kore' })).json()).toEqual({ name: 'auth_tokens/mock' })
    expect(await (await post('voices', { page: 'next+' })).json()).toEqual({ voices: ['Kore'], next: 'more' })
    expect(await (await post('delegate', { contents: [{ role: 'user', parts: [{ text: '查询状态' }] }] })).json()).toEqual({ candidates: [] })
    expect(google).toHaveBeenCalledTimes(3)
  } finally { vi.unstubAllGlobals() }
})

it('ignores environment keys for official text and voice and returns 404 for every disabled Live route', async () => {
  vi.stubEnv('GEMINI_API_KEY', 'environment-google')
  vi.stubEnv('OPENAI_API_KEY', 'environment-openai')
  try {
    for (const provider of ['openai', 'gemini', 'deepseek']) {
      const deepseek = provider === 'deepseek'
      const key = deepseek ? 'deepseek-test-key' : ''
      const textUpstream = await listen((req, res) => {
        expect(req.headers.authorization).toBe('Bearer deepseek-test-key')
        res.end('{"ok":true}')
      })
      const origin = await proxy('', { provider, endpoint: deepseek ? textUpstream + '/chat/completions' : '',
        api_key: key, live: ['openai', 'gemini'],
        openai_api_key: deepseek ? 'configured-openai' : '', gemini_api_key: deepseek ? 'configured-google' : '' })
      const config = await (await fetch(origin + '/config.json')).json()
      expect(readConfig(config).live).toBeUndefined()
      expect(config).not.toHaveProperty('live_providers')
      expect(config.enabled).toBe(deepseek)
      const init = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }
      for (const route of ['session', 'gemini/session', 'gemini/voices', 'gemini/delegate'])
        expect((await fetch(origin + '/ai/live/' + route, init)).status).toBe(404)
      const response = await fetch(origin + '/ai/chat/completions', init)
      if (deepseek) expect(await response.json()).toEqual({ ok: true })
      else expect(response.status).toBe(503)
    }
  } finally { vi.unstubAllEnvs() }
})
