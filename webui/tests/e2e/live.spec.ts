import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'
import type { AuditEvent } from '../../src/lib/session-log'

async function downloadEvents(page: Page): Promise<AuditEvent[]> {
  const ready = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出 AI 运行日志' }).click()
  const path = await (await ready).path()
  return JSON.parse(await readFile(path!, 'utf8')).events
}

test.use({ permissions: ['microphone'], launchOptions: {
  args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--autoplay-policy=no-user-gesture-required'],
} })

test('Live voice queries RC and applies the English task once over a local WebRTC call', async ({ page, request }, info) => {
  test.skip(!!process.env.RC_WEBUI_E2E_URL, '使用本地 example 模拟任务接口')
  const api = process.env.RC_WEBUI_TEST_API || 'http://127.0.0.1:18766'
  expect((await request.post(api + '/test/reset')).ok()).toBeTruthy()
  await page.route('**/config.json', route => route.fulfill({ json: { llm: false, enabled: false, live: true, model: '', timeout_s: 3 } }))
  const english = 'Pick up the red cup with the left hand.'
  const writes: unknown[] = []
  page.on('request', r => {
    if (r.url().endsWith('/mcp') && r.method() === 'POST') {
      const data = r.postDataJSON()
      if (data.params?.name === 'policy_command') writes.push(data.params.arguments)
    }
  })
  let releaseReceipt!: () => void
  const receiptGate = new Promise<void>(resolve => { releaseReceipt = resolve })
  await page.route('**/mcp', async route => {
    const req = route.request()
    if (req.method() === 'POST' && req.postDataJSON()?.params?.name === 'get_operation' && writes.length)
      await receiptGate
    await route.continue()
  })
  // Answer with a second real WebRTC peer. Only the OpenAI service and microphone source are simulated.
  let calls = 0
  await page.route('**/ai/live/session', async route => {
    expect(route.request().postDataJSON().voice).toBe('quartz')
    const sdp = await page.evaluate(async ({ offer, english, scenario }) => {
      const peer = new RTCPeerConnection()
      const results: Record<string, unknown>[] = []
      const imageCameras: string[] = []
      const announcements: string[] = []
      Object.assign(window, { liveMock: { peer, results, imageCameras, announcements } })
      peer.ondatachannel = ({ channel }) => {
        let step = 0, delegation = 'delegate'
        const send = (event: unknown) => channel.send(JSON.stringify(event))
        const tool = (name: string, args: unknown, id: string) => {
          const nested = (event: unknown) => send({ type: 'response.event', delegation_id: delegation, event })
          nested({ type: 'response.created', response: { id } })
          const item = { type: 'function_call', status: 'completed', call_id: id, name, arguments: JSON.stringify(args) }
          nested({ type: 'response.output_item.done', item })
          nested({ type: 'response.output_item.done', item }) // repeated delivery must not repeat a write
          nested({ type: 'response.completed', response: { id, output: [] } })
        }
        channel.onopen = () => {
          send({ type: 'session.started', session: { id: 'live_mock' } })
          send({ type: 'session.input_transcript.delta', delta: '把任务改成用左手拿起红色杯子' })
          send({ type: 'session.output_transcript.delta', delta: '模型回复正文' })
          if (scenario === 2) { send({ type: 'session.closed' }); return }
          send({ type: 'session.delegation.created', delegation: { id: delegation } })
          if (scenario === 3) { tool('camera_snapshot', {}, 'no-permission'); return }
          tool('robot_status', {}, 'read')
        }
        channel.onmessage = ({ data }) => {
          const msg = JSON.parse(data)
          if (msg.type === 'response.item.create' && msg.item.type === 'function_call_output') results.push(JSON.parse(msg.item.output))
          if (msg.type === 'session.commentary.append') announcements.push(msg.content)
          if (msg.item?.type === 'message' && msg.item.content[1]?.image_url?.startsWith('data:image/jpeg;base64,/9j/'))
            imageCameras.push(msg.item.content[0].text)
          if (msg.type === 'response.create' && scenario === 3) {
            switch (step++) {
              case 0:
                delegation = 'visual-turn'
                send({ type: 'session.input_transcript.delta', delta: 'Sage，看看头部相机画面' })
                send({ type: 'session.delegation.created', delegation: { id: delegation } })
                tool('mcp_catalog', { name: null }, 'catalog')
                break
              case 1: tool('mcp_call', { name: 'record', arguments_json: '{"action":"status"}' }, 'record-status'); break
              case 2: tool('mcp_call', { name: 'policy_command', wait_for_completion: true, arguments_json: JSON.stringify({
                instance_id: 'example', command: 'set-message', args: ['Sage MCP fixture'],
              }) }, 'policy-write'); break
              case 3: tool('camera_snapshot', {}, 'photo'); break
              case 4: tool('camera_snapshot', {}, 'reuse-denied'); break
            }
          } else if (msg.type === 'response.create') {
            if (step++ === 0) tool('change_task', { instance_id: 'example', task_english: english }, 'write')
            else if (step === 2) {
              delegation = 'progress'
              send({ type: 'session.delegation.created', delegation: { id: delegation } })
              tool('background_status', { job_id: results[1]?.job_id }, 'progress-read')
            }
          }
          if (msg.type === 'session.close') send({ type: 'session.closed' })
        }
      }
      await peer.setRemoteDescription({ type: 'offer', sdp: offer })
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      peer.addTrack(stream.getAudioTracks()[0], stream)
      await peer.setLocalDescription(await peer.createAnswer())
      if (peer.iceGatheringState !== 'complete') await new Promise<void>(resolve => {
        peer.onicegatheringstatechange = () => { if (peer.iceGatheringState === 'complete') resolve() }
      })
      return peer.localDescription!.sdp
    }, { offer: route.request().postDataJSON().sdp, english, scenario: ++calls })
    await route.fulfill({ status: 201, json: { session: { id: 'live_mock' }, transport: { type: 'webrtc', sdp } } })
  })
  await page.goto('/monitor')
  await page.getByRole('button', { name: '通话设置' }).click()
  await page.getByLabel('预设音色').selectOption('quartz')
  await page.keyboard.press('Escape')
  const input = page.getByRole('textbox', { name: '命令输入' })
  await input.fill('草稿')
  await page.getByRole('button', { name: '开始语音通话' }).click()
  await expect(page.getByRole('img', { name: '麦克风实时输入波形' })).toBeVisible()
  await expect(input).toHaveCount(0)
  const history = page.getByRole('region', { name: 'Agent 操作历史' })
  const toggle = page.getByRole('button', { name: 'History · Agent 操作历史' })
  await toggle.click()
  const action = history.getByRole('listitem').filter({ hasText: 'change_task' })
  try {
    await expect(action).toContainText(/已受理|执行中/)
    await expect.poll(() => page.evaluate(() => (window as any).liveMock.results[2])).toMatchObject({
      jobs: [{ tool: 'change_task', status: expect.stringMatching(/queued|running/) }],
    })
    await page.screenshot({ path: info.outputPath('history-pending.png') })
    await toggle.click()
    await expect(history).toBeHidden()
  } finally { releaseReceipt() }
  await expect(page.getByRole('status')).toContainText(english, { timeout: 18000 })
  await toggle.click()
  await expect(action).toContainText('已完成')
  await page.keyboard.press('Escape')
  await expect(history).toBeHidden()
  await expect.poll(() => page.evaluate(() => (window as any).liveMock.announcements)).toEqual([expect.stringContaining('任务描述已更新')])
  const result = await (await request.get(api + '/test/batch-state')).json()
  expect(result.config.params.message).toBe(english)
  expect(writes).toEqual([expect.objectContaining({ instance_id: 'example', command: 'switch-task', args: [english],
    expected_control: expect.objectContaining({ run_id: expect.any(String) }) })])
  await expect.poll(() => page.evaluate(() => (window as unknown as { liveMock: { results: unknown[] } }).liveMock.results)).toEqual([
    expect.objectContaining({
      connector: expect.objectContaining({ configured_source: 'mock', connected: true }),
      instances: expect.arrayContaining([expect.objectContaining({
        instance_id: 'example', source_id: 'example', description: expect.stringContaining('无模型'),
        can_change_task: true,
      })]),
    }),
    expect.objectContaining({ tool: 'change_task', operation_id: expect.any(String), background: true }),
    expect.objectContaining({ jobs: expect.any(Array) }),
  ])
  const during = await downloadEvents(page)
  expect(during.every(event => event.liveCallId === 1)).toBe(true)
  expect(during.map(event => event.type)).toEqual(expect.arrayContaining([
    'live.call.connected', 'live.input_transcript.delta', 'live.output_transcript.delta', 'live.delegation.created',
  ]))
  expect(during.filter(event => event.type === 'live.tool.called').map(event => event.data)).toEqual([
    { tool: 'robot_status' }, { tool: 'change_task' }, { tool: 'background_status' },
  ])
  expect(during).toEqual(expect.arrayContaining([
    expect.objectContaining({ type: 'live.rc.result', data: { tool: 'robot_status', status: 'succeeded' } }),
    ...['take', 'policy_command'].map(tool => expect.objectContaining({ type: 'live.rc.receipt', data: { tool, status: 'succeeded' } })),
  ]))
  expect(during.some(event => event.type === 'live.call.ended')).toBe(false)
  await page.getByRole('button', { name: '结束通话' }).click()
  await expect(page.getByText('语音通话已结束。')).toBeVisible()
  await expect(input).toHaveValue('草稿')
  await expect(page.getByRole('img', { name: '麦克风实时输入波形' })).toHaveCount(0)
  expect(await page.locator('audio').evaluate(element => (element as HTMLAudioElement).srcObject)).toBeNull()
  await page.getByRole('button', { name: '开始语音通话' }).click()
  await expect.poll(() => calls).toBe(2)
  await expect(page.getByText('语音通话已结束。')).toBeVisible()
  const events = await downloadEvents(page)
  const second = events.filter(event => event.liveCallId === 2)
  expect(second.map(event => event.type)).toContain('live.output_transcript.delta')
  expect(second.map(event => event.type)).not.toContain('live.delegation.created')
  expect(second.map(event => event.type)).not.toContain('live.tool.called')
  expect(second.at(-1)).toMatchObject({ type: 'live.call.ended', data: { reason: 'session_closed' } })
  for (const text of [english, '把任务改成用左手拿起红色杯子', '模型回复正文', 'live_mock', 'v=0', 'expected_control'])
    expect(JSON.stringify(events)).not.toContain(text)
  await page.getByRole('button', { name: '开始语音通话' }).click()
  await expect.poll(() => page.evaluate(() => {
    const { results, imageCameras } = (window as unknown as { liveMock: { results: Record<string, unknown>[]; imageCameras: string[] } }).liveMock
    return { results, imageCameras }
  }), { timeout: 18000 }).toMatchObject({
    results: [
      { error: expect.any(String) }, { tools: expect.arrayContaining([expect.objectContaining({ name: 'move_eef' })]) },
      { tool: 'record' }, { tool: 'policy_command', result: { status: 'succeeded' } },
      { cameras: ['head'], status: 'captured' }, { error: expect.any(String) },
    ], imageCameras: ['Camera: head'],
  })
  await page.getByRole('button', { name: '结束通话' }).click()
  const withPhoto = await downloadEvents(page)
  expect((await (await request.get(api + '/test/batch-state')).json()).config.params.message).toBe('Sage MCP fixture')
  expect(withPhoto).toContainEqual(expect.objectContaining({ type: 'live.mcp.called', data: { tool: 'record' } }))
  expect(JSON.stringify(withPhoto)).not.toContain('base64')
  expect(JSON.stringify(withPhoto)).not.toContain('Sage MCP fixture')
})

test('cancelling while microphone permission is pending releases late tracks without creating a session', async ({ page }) => {
  await page.route('**/config.json', route => route.fulfill({ json: { llm: false, enabled: false, live: true, model: '', timeout_s: 3 } }))
  let offers = 0
  await page.route('**/ai/live/session', route => { offers++; return route.abort() })
  await page.addInitScript(() => {
    const getMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices)
    let release!: () => void
    const wait = new Promise<void>(resolve => { release = resolve })
    Object.assign(window, { releaseMicrophone: release })
    navigator.mediaDevices.getUserMedia = async constraints => {
      const media = await getMedia(constraints)
      Object.assign(window, { testMicrophone: media })
      await wait
      return media
    }
  })
  await page.goto('/monitor')
  await page.getByRole('button', { name: '开始语音通话' }).click()
  await expect(page.getByRole('textbox', { name: '命令输入' })).toBeVisible()
  await expect(page.getByRole('img', { name: '麦克风实时输入波形' })).toHaveCount(0)
  await page.getByRole('button', { name: '取消连接' }).click()
  await expect(page.getByRole('button', { name: '开始语音通话' })).toBeVisible()
  const cancelled = await downloadEvents(page)
  expect(cancelled.map(event => event.type)).toEqual(['live.call.requested', 'live.call.ended'])
  expect(cancelled.at(-1)?.data).toEqual({ reason: 'cancelled' })
  await page.evaluate(() => (window as unknown as {releaseMicrophone: () => void}).releaseMicrophone())
  await expect.poll(() => page.evaluate(() =>
    (window as unknown as {testMicrophone?: MediaStream}).testMicrophone?.getAudioTracks()[0]?.readyState)).toBe('ended')
  expect(offers).toBe(0)
})

test('microphone waveform follows input amplitude and restores the draft on a failed handshake', async ({ page }, info) => {
  await page.route('**/config.json', route => route.fulfill({ json: { llm: false, enabled: false, live: true, model: '', timeout_s: 3 } }))
  let finishHandshake!: () => void
  const hold = new Promise<void>(resolve => { finishHandshake = resolve })
  await page.route('**/ai/live/session', async route => { await hold; await route.fulfill({ status: 503 }) })
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext()
      const tone = context.createOscillator()
      const gain = context.createGain()
      const output = context.createMediaStreamDestination()
      gain.gain.value = 0
      tone.connect(gain).connect(output)
      tone.start()
      await context.resume()
      Object.assign(window, { setMicrophoneEnvelope(values: number[]) {
        gain.gain.cancelScheduledValues(context.currentTime)
        values.forEach((value, i) => gain.gain.linearRampToValueAtTime(value, context.currentTime + .06 * i))
      } })
      return output.stream
    }
  })
  try {
    await page.goto('/monitor')
    const input = page.getByRole('textbox', { name: '命令输入' })
    await input.fill('保留这条草稿')
    await page.getByRole('button', { name: '开始语音通话' }).click()
    const plot = page.getByRole('img', { name: '麦克风实时输入波形' }).locator('canvas')
    await expect(plot).toBeVisible()
    await expect(input).toHaveCount(0)
    const inkRows = (position = .95) => plot.evaluate((canvas, fraction) => {
      const surface = canvas as HTMLCanvasElement
      // The right edge is the newest ~0.2 s. Count rows of actual plotted pixels.
      const width = Math.ceil(surface.width * .05)
      const left = Math.min(surface.width - width, Math.floor(surface.width * fraction))
      const { data } = surface.getContext('2d')!.getImageData(left, 0, width, surface.height)
      let rows = 0
      for (let row = 0; row < surface.height; row++) {
        const start = row * width * 4 + 3
        for (let x = 0; x < width; x++) {
          if (data[start + x * 4]) { rows++; break }
        }
      }
      return rows / surface.height
    }, position)
    await expect.poll(inkRows).toBeGreaterThan(0)
    await expect.poll(inkRows).toBeLessThan(.12)
    const setEnvelope = (values: number[]) => page.evaluate(levels => {
      (window as unknown as { setMicrophoneEnvelope: (values: number[]) => void }).setMicrophoneEnvelope(levels)
    }, values)
    await setEnvelope([.5])
    await expect.poll(inkRows).toBeGreaterThan(.55)
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(inkRows).toBeGreaterThan(.55)
    const phrase = [0, .01, .12, .56, .09, .025, 0, 0, .01, .08, .43, .04, 0, .06, .31, .07, 0, 0]
    await setEnvelope([...phrase, ...phrase, ...phrase, ...phrase])
    await expect.poll(() => inkRows(.02)).toBeGreaterThan(.25)
    await page.locator('.composer-shell').screenshot({ path: info.outputPath('microphone-waveform.png') })
    await setEnvelope([0])
    await expect.poll(inkRows).toBeLessThan(.12)
    finishHandshake()
    await expect(input).toHaveValue('保留这条草稿')
    await expect(plot).toHaveCount(0)
    const events = await downloadEvents(page)
    expect(events.find(event => event.type === 'live.handshake')?.data).toEqual({ httpStatus: 503 })
    expect(events.map(event => event.type)).not.toContain('live.call.connected')
    expect(events.at(-1)).toMatchObject({ type: 'live.call.ended', data: { reason: 'connect_error' } })
  } finally { finishHandshake() }
})

test('remembers separate GPT and Gemini presets and runs a Neon delegation during PCM audio capture', async ({ page }) => {
  await page.route('**/config.json', route => route.fulfill({ json: {
    llm: false, enabled: false, live: true, live_providers: ['openai', 'gemini'], model: '', timeout_s: 3,
  } }))
  await page.route('**/ai/live/gemini/voices', route => route.fulfill({ json: { voices: ['CatalogFixture'], next: '' } }))
  await page.route('**/ai/live/gemini/session', route => {
    expect(route.request().postDataJSON()).toEqual({ voice: 'CatalogFixture' })
    return route.fulfill({ json: { name: 'auth_tokens/test' } })
  })
  let rounds = 0
  const receipt = '已查询后台任务'
  await page.route('**/ai/live/gemini/delegate', route => {
    const { contents } = route.request().postDataJSON()
    if (++rounds === 2) {
      expect(contents[1].parts[0].thoughtSignature).toBe('signature')
      expect(contents[2].parts[0].functionResponse.response.jobs).toBeInstanceOf(Array)
    }
    const parts = rounds === 1 ? [{ thoughtSignature: 'signature', functionCall: { name: 'background_status', args: { job_id: null } } }] : [{ text: receipt }]
    return route.fulfill({ json: { candidates: [{ finishReason: 'STOP', content: { role: 'model', parts } }] } })
  })
  let packets = 0
  const replies: unknown[] = []
  await page.routeWebSocket('wss://generativelanguage.googleapis.com/**', ws => {
    expect(new URL(ws.url()).searchParams.get('access_token')).toBe('auth_tokens/test')
    ws.onMessage(data => {
      const event = JSON.parse(data.toString())
      if (event.setup) {
        expect(event.setup.model).toBe('models/gemini-4-live')
        ws.send(JSON.stringify({ setupComplete: {} }))
      }
      if (event.realtimeInput) {
        expect(event.realtimeInput.audio.mimeType).toBe('audio/pcm;rate=16000')
        expect(Buffer.from(event.realtimeInput.audio.data, 'base64').length).toBe(640)
        if (++packets === 1) {
          ws.send(JSON.stringify({ serverContent: { inputTranscription: { text: '后台任务怎样了', finished: true },
            modelTurn: { parts: [{ inlineData: { mimeType: 'audio/pcm;rate=24000', data: 'AAAAAA==' } }] } } }))
          ws.send(JSON.stringify({ serverContent: { interrupted: true } }))
          const call = JSON.stringify({ toolCall: { functionCalls: [{ id: 'delegation-1', name: 'delegate', args: { request: '查询后台任务' } }] } })
          ws.send(call)
          ws.send(call)
        }
      }
      if (event.toolResponse) replies.push(...event.toolResponse.functionResponses)
    })
  })
  await page.goto('/monitor')
  const settings = page.getByRole('button', { name: '通话设置' })
  const provider = page.getByLabel('通话模型'), voice = page.getByLabel('预设音色')
  await settings.click()
  await voice.selectOption('cedar')
  await provider.selectOption('gemini')
  await page.getByLabel('搜索音色').fill('Fixture')
  await voice.selectOption('CatalogFixture')
  await page.reload()
  await settings.click()
  await expect(provider).toHaveValue('gemini')
  await expect(voice).toHaveValue('CatalogFixture')
  await provider.selectOption('openai')
  await expect(voice).toHaveValue('cedar')
  await provider.selectOption('gemini')
  await settings.click()
  await page.getByRole('button', { name: '开始语音通话' }).click()
  await expect(settings).toBeDisabled()
  await expect.poll(() => replies).toEqual([{ id: 'delegation-1', name: 'delegate', response: { result: receipt }, scheduling: 'WHEN_IDLE' }])
  expect(rounds).toBe(2)
  expect(packets).toBeGreaterThan(0)
  await page.getByRole('button', { name: '结束通话' }).click()
  await expect(settings).toBeEnabled()
  const events = await downloadEvents(page)
  for (const text of ['auth_tokens', '后台任务怎样了', 'signature', 'AAAAAA==']) expect(JSON.stringify(events)).not.toContain(text)
})

test('Gemini delegates one task change to Neon and reports the final mock RC receipt', async ({ page, request }) => {
  test.skip(!!process.env.RC_WEBUI_E2E_URL, '仅使用本地 example 模拟任务接口')
  const api = process.env.RC_WEBUI_TEST_API || 'http://127.0.0.1:18766'
  expect((await request.post(api + '/test/reset')).ok()).toBeTruthy()
  const task = 'Pick up the red cup with the left hand.'
  let writes = 0, rounds = 0
  page.on('request', r => {
    if (r.url().endsWith('/mcp') && r.method() === 'POST' && r.postDataJSON().params?.name === 'policy_command') writes++
  })
  await page.route('**/config.json', route => route.fulfill({ json: {
    llm: false, enabled: false, live: true, live_providers: ['gemini'], model: '', timeout_s: 3,
  } }))
  await page.route('**/ai/live/gemini/session', route => route.fulfill({ json: { name: 'auth_tokens/test' } }))
  await page.route('**/ai/live/gemini/delegate', route => {
    const { contents } = route.request().postDataJSON()
    const call = ++rounds === 1 ? { name: 'robot_status', args: {} } : {
      name: 'change_task', args: { instance_id: 'example', task_english: task, wait_for_completion: false },
    }
    if (rounds === 2) expect(contents.at(-1).parts[0].functionResponse.response.instances[0].instance_id).toBe('example')
    const parts = rounds <= 2 ? [{ functionCall: call }] : [{ text: '任务描述已更新。' }]
    return route.fulfill({ json: { candidates: [{ finishReason: 'STOP', content: { role: 'model', parts } }] } })
  })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/mcp', async route => {
    if (route.request().method() === 'POST' && route.request().postDataJSON().params?.name === 'get_operation' && writes) await gate
    await route.continue()
  })
  const responses: { response: { result?: string; error?: string } }[] = []
  await page.routeWebSocket('wss://generativelanguage.googleapis.com/**', ws => {
    ws.onMessage(data => {
      const event = JSON.parse(data.toString())
      if (event.setup) {
        ws.send(JSON.stringify({ setupComplete: {} }))
        const call = JSON.stringify({ toolCall: { functionCalls: [{
          id: 'task-1', name: 'delegate', args: { request: '把当前策略的任务改成用左手拿起红色杯子' },
        }] } })
        ws.send(call)
        ws.send(call)
      }
      if (event.toolResponse) responses.push(...event.toolResponse.functionResponses)
    })
  })
  await page.goto('/monitor')
  await page.getByRole('button', { name: '开始语音通话' }).click()
  try {
    await expect.poll(() => writes).toBe(1)
    await expect(page.getByText(/后台任务 #\d+ 已受理/)).toBeVisible()
    expect(responses).toHaveLength(0)
  } finally { release() }
  await expect.poll(() => responses).toHaveLength(1)
  expect(responses[0].response.result).toContain('任务描述已更新')
  expect((await (await request.get(api + '/test/batch-state')).json()).config.params.message).toBe(task)
  expect(rounds).toBe(2)
  expect(writes).toBe(1)
  await page.getByRole('button', { name: '结束通话' }).click()
})
