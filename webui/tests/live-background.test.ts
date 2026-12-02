import { describe, expect, it, vi } from 'vitest'
import { useAgentActivity } from '../src/lib/agent-activity'
import { backgroundLiveTools } from '../src/lib/live-background'
import { PlanExecutor, type Payload } from '../src/lib/commands'
import { fixtureGateway } from './agent-fixtures'

function setup() {
  const gateway = fixtureGateway()
  gateway.state.control_owner = 'mcp'
  const original = gateway.call.getMockImplementation()!
  let finish!: (p: Payload) => void
  const receipt = new Promise<Payload>(r => { finish = r })
  gateway.call.mockImplementation(async (name, args, guard) => {
    if (name === 'command') return { operation_id: 'op42', status: 'queued' }
    if (name === 'get_operation') return receipt
    return original(name, args, guard)
  })
  const activity = useAgentActivity(), notify = vi.fn(), call = new AbortController()
  let locked = false
  const run = backgroundLiveTools({ gateway, executor: new PlanExecutor(gateway, { pollMs: 1 }), activity,
    persist() {}, observer() {}, feedback() {}, lockWrite() { if (locked) throw Error('控制操作正在执行'); locked = true },
    releaseWrite() { locked = false },
  })
  const catalog = (scope: string) => run('mcp_catalog', { name: null }, call.signal, scope)
  const submit = (scope: string, wait = false) => run('mcp_call', { name: 'command', arguments_json: '{"line":"reset"}', wait_for_completion: wait }, call.signal, scope, notify)
  return { catalog, submit, run, gateway, activity, call, notify, finish: (status = 'succeeded') =>
    finish({ operation_id: 'op42', status, completion_control: { ...gateway.state } }) }
}
describe('background Live work', () => {
  it('returns admission before completion, allows another delegation to read, and never repeats the pending write', async () => {
    const f = setup()
    await f.catalog('first')
    const ack = await f.submit('first')
    expect(ack).toMatchObject({ background: true, operation_id: 'op42', status: 'queued' })
    expect(f.notify).not.toHaveBeenCalled()
    const progress = await f.run('background_status', { job_id: ack.job_id }, f.call.signal, 'progress')
    expect(progress.jobs).toMatchObject([{ tool: 'command', operation_id: 'op42', status: 'queued' }])
    await f.catalog('other')
    const read = await f.run('mcp_call', { name: 'props', arguments_json: '{}' }, f.call.signal, 'other')
    expect(read.tool).toBe('props')
    await expect(f.submit('other')).rejects.toThrow('控制操作')
    f.finish()
    await vi.waitFor(() => expect(f.notify).toHaveBeenCalledTimes(1))
    expect(f.activity.rows.value.find(r => r.id === ack.job_id)?.state).toBe('succeeded')
    expect(f.gateway.call.mock.calls.filter(([n]) => n === 'command')).toHaveLength(1)
  })
  it('retains the failed receipt after hangup without a late spoken message', async () => {
    const f = setup()
    await f.catalog('first'); const ack = await f.submit('first')
    f.call.abort(); f.finish('failed')
    await vi.waitFor(() => expect(f.activity.rows.value.find(r => r.id === ack.job_id)?.state).toBe('failed'))
    expect(f.notify).not.toHaveBeenCalled()
  })
  it('keeps an unacknowledged write unconfirmed and does not announce or retry it', async () => {
    const f = setup()
    await f.catalog('first')
    const orig = f.gateway.call.getMockImplementation()!
    f.gateway.call.mockImplementation((name, args, guard) => name === 'command' ? Promise.reject(Error('transport lost')) : orig(name, args, guard))
    await expect(f.submit('first')).rejects.toThrow('transport lost')
    expect(f.activity.rows.value[0]).toMatchObject({ tool: 'command', state: 'unknown' })
    expect(f.notify).not.toHaveBeenCalled()
    expect(f.gateway.call.mock.calls.filter(([name]) => name === 'command')).toHaveLength(1)
  })

  it('never treats an implicit take as acceptance of change_task, or submits the next write after hangup', async () => {
    const f = setup()
    f.gateway.state.control_owner = 'policy'
    f.gateway.policy_commands.policies[0].commands[0].name = 'switch-task'
    await f.catalog('chain')
    const original = f.gateway.call.getMockImplementation()!
    f.gateway.call.mockImplementation((name, args, guard) => name === 'take'
      ? Promise.resolve({ operation_id: 'take-only', status: 'queued' }) : original(name, args, guard))
    const task = f.run('change_task', { instance_id: 'example-0', task_english: 'Pick up the cup.' }, f.call.signal, 'chain', f.notify)
    const rejected = expect(task).rejects.toThrow()
    await vi.waitFor(() => expect(f.activity.rows.value.find(r => r.tool === 'take')?.state).toBe('queued'))
    expect(f.activity.rows.value.find(r => r.tool === 'change_task')?.operationId).toBeUndefined()
    f.call.abort()
    f.finish()
    await rejected
    expect(f.gateway.call.mock.calls.filter(([name]) => name === 'policy_command')).toHaveLength(0)
    expect(f.notify).not.toHaveBeenCalled()
  })

  it('waits for a prerequisite and returns the verified terminal result to its delegation', async () => {
    const f = setup()
    await f.catalog('chain')
    let settled = false
    const result = f.submit('chain', true).then(v => { settled = true; return v })
    await vi.waitFor(() => expect(f.activity.rows.value[0].state).toBe('queued'))
    expect(settled).toBe(false)
    f.finish()
    expect(await result).toMatchObject({ result: { status: 'succeeded' } })
    expect(f.notify).not.toHaveBeenCalled()
  })
})
