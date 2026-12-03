import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import configuration from '../../server-config.mjs'

test('Sage uses the structured MCP catalog and sends DeepSeek images only for a current visual request', async ({ page }) => {
  const settings = configuration.parseConfig({ provider: 'deepseek', model: 'deepseek-flash', timeout_s: 5,
    api_key: 'test-text', live: ['openai', 'gemini'], openai_api_key: 'test-openai', gemini_api_key: 'test-gemini' })
  await page.route('**/config.json', route => route.fulfill({ json: configuration.publicConfig(settings) }))
  const requests: { names: string[]; cameras: string[]; imageCount: number }[] = []
  let snapshots = 0
  page.on('request', r => {
    if (r.method() === 'POST' && new URL(r.url()).pathname === '/mcp') {
      const p = r.postDataJSON().params
      if (p?.name === 'state' && p.arguments.include_images) snapshots++
    }
  })
  await page.route('**/ai/chat/completions', async route => {
    const { messages } = route.request().postDataJSON()
    expect(messages[0].content).toContain('你叫 Sage')
    const { capabilities } = JSON.parse(messages[1].content)
    const names = capabilities.tools.map((t: { name: string }) => t.name)
    const content = messages[2].content
    const blocks: { type: string; text?: string; image_url?: { url: string } }[] = Array.isArray(content) ? content : []
    requests.push({ names, cameras: blocks.filter(b => b.type === 'text').slice(1).map(b => b.text!),
      imageCount: blocks.filter(b => b.type === 'image_url' && b.image_url?.url.startsWith('data:image/jpeg;base64,/9j/')).length })
    const decision = requests.length === 1 ? { message: '读取录制状态', tool_call: { name: 'record', arguments: { action: 'status' } } }
      : { message: '已核对本轮请求' + requests.length, tool_call: null }
    await route.fulfill({ json: { choices: [{ message: { content: JSON.stringify(decision) }, finish_reason: 'stop' }] } })
  })
  await page.goto('/monitor')
  const input = page.getByRole('textbox', { name: '自然语言指令' })
  await expect(page.getByRole('button', { name: '语音转文字' })).toBeVisible()
  await expect(page.getByRole('button', { name: '开始语音通话' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '通话设置' })).toHaveCount(0)
  const send = page.getByRole('button', { name: '发送指令' })
  for (const [text, round] of [['查询录制状态', 2], ['看看头部和右腕相机画面', 3], ['不要看图，查询当前状态', 4]] as const) {
    await input.fill(text)
    await send.click()
    await expect(page.getByRole('status')).toContainText('已核对本轮请求' + round)
  }
  expect(requests.map(r => r.imageCount)).toEqual([0, 0, 2, 0])
  expect(requests[2].cameras).toEqual(['head', 'right_wrist'])
  expect(requests[0].names).toEqual(expect.arrayContaining(['take', 'return', 'move_eef', 'move_joints', 'switch_connector', 'policy_chain', 'policy_config']))
  expect(requests[0].names).not.toContain('tui_command')
  expect(requests[0].names).not.toContain('cancel_tui_command')
  expect(snapshots).toBe(1)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'History · Agent 操作历史' }).click()
  const panel = page.getByRole('region', { name: 'Agent 操作历史' })
  await expect(panel.getByRole('listitem').filter({ hasText: 'record' })).toContainText('已完成')
  await expect(panel).toBeInViewport()
  await panel.getByRole('button', { name: '关闭操作历史' }).click()
  await expect(panel).toBeHidden()
  const downloading = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出 AI 运行日志' }).click()
  const log = await readFile((await (await downloading).path())!, 'utf8')
  expect(log).toContain('model.image_inputs')
  expect(log).not.toContain('data:image/jpeg;base64,')
})
