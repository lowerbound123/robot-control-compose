import { describe, expect, it, vi } from 'vitest'
import { fixtureGateway, tool } from './agent-fixtures'
import { PlanExecutor } from '../src/lib/commands'
import { liveTools } from '../src/lib/live-tools'

function robotFixture() {
  const gateway = fixtureGateway()
  gateway.state.state = 'running'
  for (const row of gateway.policy_commands.policies) {
    row.commands = [{ ...row.commands[0], name: 'switch-task', help: '修改任务' }]
  }
  const writes: unknown[] = []
  const original = gateway.call.getMockImplementation()!
  gateway.call.mockImplementation(async (name, args, expected) => {
    if (name !== 'take' && name !== 'policy_command') return original(name, args, expected)
    expect(expected).toEqual(gateway.state)
    writes.push({ name, args })
    if (name === 'take') Object.assign(gateway.state, { control_owner: 'mcp', state: 'paused', control_epoch: 2 })
    return { operation_id: name + '-id', status: 'succeeded', completion_control: { ...gateway.state } }
  })
  const run = liveTools(gateway, new PlanExecutor(gateway), vi.fn())
  const signal = new AbortController().signal
  return { gateway, writes, run, signal }
}
const english = 'Pick up the red cup with the left hand.'
describe('Live robot tools', () => {
  it('discovers the same structured tools as the text agent and runs reads and guarded writes', async () => {
    const { run, writes, signal, gateway } = robotFixture()
    const native = (await gateway.catalog()).tools.map(t => t.name).filter(n => !['tui_command', 'cancel_tui_command'].includes(n))
    const invoke = (name: string, args = {}) => run('mcp_call', { name, arguments_json: JSON.stringify(args) }, signal)
    await expect(invoke('take')).rejects.toThrow('目录')
    const catalog = await run('mcp_catalog', { name: null }, signal)
    expect((catalog.tools as { name: string }[]).map(t => t.name)).toEqual(native)
    await invoke('props')
    expect(writes).toEqual([])
    expect((await run('mcp_catalog', { name: 'take' }, signal)).parameters).toMatchObject({ type: 'object' })
    await invoke('take')
    await invoke('policy_command', { instance_id: 'example-1', command: 'switch-task', args: [english] })
    expect(writes).toHaveLength(2)
    await expect(invoke('tui_command', { text: 'exit' })).rejects.toThrow()
    await run('mcp_catalog', {}, signal)
    gateway.state.control_epoch++
    await expect(invoke('take')).rejects.toThrow('代次')
    expect(writes).toHaveLength(2)
  })
  it('looks up exact instances and commits only the translated task through guarded MCP receipts', async () => {
    const { run, writes, signal } = robotFixture()
    const status = await run('robot_status', {}, signal)
    expect(status.project).toBe('robot-control-compose')
    expect(status.instances).toEqual(['example-0', 'example-1'].map(instance_id => ({
      instance_id, source_id: 'example', description: '', can_change_task: true,
    })))
    expect(status.installed_sources).toEqual(['example'])
    expect(writes).toEqual([])
    const result = await run('change_task', { instance_id: 'example-1', task_english: english }, signal)
    expect(writes).toEqual([{ name: 'take', args: { wait: false } },
      { name: 'policy_command', args: { wait: false, instance_id: 'example-1', command: 'switch-task', args: [english] } }])
    expect(result).toMatchObject({ task_english: english, operation_id: 'policy_command-id', state: 'paused', control_owner: 'mcp' })
  })
  it.each([
    { profile: null, lookup: 'show', reply: { robot: { connector: 'body' }, connectors: { body: { source: 'mock', config: 'private-device-file' } } }, source: 'mock' },
    { profile: 'lab', lookup: 'connector_profiles', reply: { result: [{ name: 'lab', valid: true, source: 'acone', config: 'private-device-file' }] }, source: 'acone' },
    { profile: 'lab', lookup: 'connector_profiles', reply: { result: [{ name: 'other', valid: true, source: 'mock' }] }, source: null },
  ])('reports the configured source for $lookup without returning private configuration', async ({ profile, lookup, reply, source }) => {
    const { gateway, run, signal, writes } = robotFixture()
    gateway.state.connector = { profile, phase: 'ready', connected: true, generation: 2 }
    const catalog = await gateway.catalog()
    if (!catalog.tools.some(t => t.name === lookup)) catalog.tools.push(tool(lookup, true))
    gateway.catalog.mockResolvedValue(catalog)
    const call = gateway.call.getMockImplementation()!
    gateway.call.mockImplementation(async (name, args, expected) => name === lookup ? reply : call(name, args, expected))
    const result = await run('robot_status', {}, signal)
    expect(result.connector).toEqual({ profile, connected: true, phase: 'ready', configured_source: source })
    expect(JSON.stringify(result)).not.toContain('private-device-file')
    expect(writes).toEqual([])
  })
  it('discards context if the connector changes during the configuration lookup', async () => {
    const { gateway, run, signal, writes } = robotFixture()
    gateway.state.connector = { profile: null, phase: 'ready', connected: true, generation: 2 }
    const catalog = await gateway.catalog()
    if (!catalog.tools.some(t => t.name === 'show')) catalog.tools.push(tool('show', true))
    gateway.catalog.mockResolvedValue(catalog)
    const call = gateway.call.getMockImplementation()!
    gateway.call.mockImplementation(async (name, args, expected) => {
      if (name === 'show') gateway.state.connector = { profile: 'lab', phase: 'ready', connected: true, generation: 3 }
      return call(name, args, expected)
    })
    await expect(run('robot_status', {}, signal)).rejects.toThrow('状态已变化')
    await expect(run('change_task', { instance_id: 'example-1', task_english: english }, signal)).rejects.toThrow('先查询')
    expect(writes).toEqual([])
  })
  it.each(['用左手拿起红色杯子', 'Pick up 红色杯子', '  ', '12', 'Do this\nthen that'])('rejects invalid task text before take: %s', async task_english => {
    const { run, writes, signal } = robotFixture()
    await run('robot_status', {}, signal)
    await expect(run('change_task', { instance_id: 'example-0', task_english }, signal)).rejects.toThrow('英文')
    expect(writes).toEqual([])
  })
  it('rejects missing target, generation changes, cancelled sessions and other tools before writes', async () => {
    const { run, writes, signal, gateway } = robotFixture()
    const args = { instance_id: 'example-1', task_english: english }
    await expect(run('change_task', args, signal)).rejects.toThrow('先查询')
    await run('robot_status', {}, signal)
    await expect(run('change_task', { ...args, instance_id: 'example' }, signal)).rejects.toThrow()
    await run('robot_status', {}, signal)
    gateway.state.control_epoch++
    await expect(run('change_task', args, signal)).rejects.toThrow('代次')
    await expect(run('change_task', args, AbortSignal.abort())).rejects.toThrow()
    await expect(run('resume', {}, signal)).rejects.toThrow()
    expect(writes).toEqual([])
  })
})
