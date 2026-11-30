import { describe, expect, it, vi } from 'vitest'
import { fixtureGateway } from './agent-fixtures'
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
  it('looks up exact instances and commits only the translated task through guarded MCP receipts', async () => {
    const { run, writes, signal } = robotFixture()
    const status = await run('robot_status', {}, signal)
    expect(status.instances).toEqual(['example-0', 'example-1'].map(instance_id => ({ instance_id, can_change_task: true })))
    expect(writes).toEqual([])
    const result = await run('change_task', { instance_id: 'example-1', task_english: english }, signal)
    expect(writes).toEqual([{ name: 'take', args: { wait: false } },
      { name: 'policy_command', args: { wait: false, instance_id: 'example-1', command: 'switch-task', args: [english] } }])
    expect(result).toMatchObject({ task_english: english, operation_id: 'policy_command-id', state: 'paused', control_owner: 'mcp' })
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
