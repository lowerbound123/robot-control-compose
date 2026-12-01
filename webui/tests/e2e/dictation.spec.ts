import { expect, test, type Page } from '@playwright/test'

interface MockRecognizer {
  lang: string
  continuous: boolean
  interimResults: boolean
  onstart?: () => void
  onresult?: (event: { results: { 0: { transcript: string }; isFinal: boolean }[] }) => void
  onerror?: (event: { error: string }) => void
  onend?: () => void
  stopped: boolean
  aborted: boolean
}
declare global {
  interface Window { testDictation: MockRecognizer }
}

async function openComposer(page: Page, live = false, direct = false) {
  await page.route('**/config.json', route => route.fulfill({ json: {
    llm: !direct, enabled: !direct, model: direct ? '' : 'deepseek-fixture', timeout_s: 3, live,
  } }))
  await page.addInitScript(() => {
    class Speech {
      stopped = false
      aborted = false
      onstart?: () => void
      start() { Object.assign(window, { testDictation: this }); this.onstart?.() }
      stop() { this.stopped = true }
      abort() { this.aborted = true }
    }
    Object.assign(window, { SpeechRecognition: undefined, webkitSpeechRecognition: Speech })
  })
  await page.goto('/monitor')
}

test('dictation fills the selected text and only explicit send submits the edited text to the text agent', async ({ page }) => {
  const chats: { model: string; messages: { content: string }[] }[] = []
  let liveSessions = 0, mcpRequests = 0
  page.on('request', req => {
    const path = new URL(req.url()).pathname
    if (path === '/ai/chat/completions') chats.push(req.postDataJSON())
    if (path === '/ai/live/session') liveSessions++
    if (path === '/mcp') mcpRequests++
  })
  await openComposer(page)
  const input = page.getByRole('textbox', { name: '自然语言指令' })
  const send = page.getByRole('button', { name: '发送指令' })
  await input.fill('请看看状态。')
  await input.evaluate(node => (node as HTMLTextAreaElement).setSelectionRange(1, 3))
  await page.getByRole('button', { name: '语音转文字' }).click()
  expect(await page.evaluate(() => window.testDictation.lang)).toBe('zh-CN')
  await page.evaluate(() => window.testDictation.onresult?.({ results: [{ 0: { transcript: '茶' }, isFinal: false }] }))
  await expect(input).toHaveValue('请茶状态。')
  await input.press('Enter')
  await expect(send).toBeDisabled()
  await page.getByRole('button', { name: '结束听写' }).click()
  expect(await page.evaluate(() => window.testDictation.stopped)).toBe(true)
  await page.evaluate(() => {
    const results = [{ 0: { transcript: '查询' }, isFinal: true }]
    window.testDictation.onresult?.({ results })
    window.testDictation.onresult?.({ results: [...results, { 0: { transcript: '机器人' }, isFinal: true }] })
    window.testDictation.onend?.()
  })
  await expect(input).toHaveValue('请查询机器人状态。')
  await expect(input).toBeEditable()
  expect(chats).toHaveLength(0)
  expect(mcpRequests).toBe(0)
  await input.fill('请查询当前策略状态')
  await send.click()
  await expect(page.getByRole('status')).toContainText('已执行')
  expect(chats[0].model).toBe('deepseek-fixture')
  expect(chats[0].messages.at(-1)?.content).toBe('请查询当前策略状态')
  expect(liveSessions).toBe(0)
})

test('errors preserve confirmed text and release the microphone for Live', async ({ page }) => {
  await openComposer(page, true)
  const input = page.getByRole('textbox', { name: '自然语言指令' })
  const dictate = page.getByRole('button', { name: '语音转文字' })
  const live = page.getByRole('button', { name: '开始语音通话' })
  await input.fill('当前')
  await dictate.click()
  await expect(live).toBeDisabled()
  await page.evaluate(() => {
    window.testDictation.onresult?.({ results: [
      { 0: { transcript: '策略' }, isFinal: true }, { 0: { transcript: '未确认' }, isFinal: false },
    ] })
    window.testDictation.onerror?.({ error: 'network' })
  })
  await expect(input).toHaveValue('当前策略')
  await expect(page.getByText('无法连接浏览器的语音识别服务，可以重试或键入文字。')).toBeVisible()
  await expect(live).toBeEnabled()
  await dictate.click()
  await page.evaluate(() => window.testDictation.onerror?.({ error: 'not-allowed' }))
  await expect(input).toHaveValue('当前策略')
  await expect(page.getByText('请允许使用麦克风后重试。')).toBeVisible()
})

test('unsupported recognition leaves keyboard input available', async ({ page }) => {
  await openComposer(page)
  await page.evaluate(() => { Object.assign(window, { webkitSpeechRecognition: undefined }) })
  await page.getByRole('button', { name: '语音转文字' }).click()
  await expect(page.getByText(/当前浏览器不支持语音识别/)).toBeVisible()
  await expect(page.getByRole('textbox', { name: '自然语言指令' })).toBeEditable()
})

test('Live reserves the microphone while permission is pending', async ({ page }) => {
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = () => new Promise<MediaStream>(() => {})
  })
  await openComposer(page, true)
  await page.getByRole('button', { name: '开始语音通话' }).click()
  const dictate = page.getByRole('button', { name: '语音转文字' })
  await expect(dictate).toBeDisabled()
  await page.getByRole('button', { name: '取消连接' }).click()
  await expect(dictate).toBeEnabled()
})

test('Live sits outside the composer and dictating a command only edits its draft', async ({ page }) => {
  const submissions: string[] = []
  page.on('request', req => {
    if (req.method() === 'POST' && ['/mcp', '/ai/live/session'].includes(new URL(req.url()).pathname)) submissions.push(req.url())
  })
  await openComposer(page, true, true)
  const input = page.getByRole('textbox', { name: '命令输入' })
  const dictate = page.getByRole('button', { name: '语音转文字' })
  const send = page.getByRole('button', { name: '发送指令' })
  const call = page.getByRole('button', { name: '开始语音通话' })
  const composer = page.locator('form.composer')
  await expect(composer.getByRole('button', { name: '语音转文字' })).toBeVisible()
  await expect(composer.getByRole('button', { name: '发送指令' })).toBeVisible()
  await expect(composer.getByRole('button', { name: '开始语音通话' })).toHaveCount(0)
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 800 })
    const [mic, arrow, phone, field] = await Promise.all([dictate, send, call, composer].map(item => item.boundingBox()))
    expect(mic!.x + mic!.width).toBeLessThan(arrow!.x)
    expect(field!.x + field!.width).toBeLessThan(phone!.x)
    expect(phone!.x + phone!.width).toBeLessThanOrEqual(width)
    expect(mic!.y).toBe(arrow!.y)
    expect(phone!.y + phone!.height / 2).toBeCloseTo(field!.y + field!.height / 2, 0)
  }
  await dictate.click()
  await expect(call).toBeDisabled()
  await page.evaluate(() => {
    window.testDictation.onresult?.({ results: [{ 0: { transcript: 'status' }, isFinal: true }] })
    window.testDictation.onend?.()
  })
  await expect(input).toHaveValue('status')
  await expect(send).toBeEnabled()
  expect(submissions).toEqual([])
})
