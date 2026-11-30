import { discoverCapabilities, object, prepareToolCall, type AgentGateway } from './agent-capabilities'
import { type Payload, type PlanExecutor, type RcStatus } from './commands'

export type LiveTool = (name: string, args: unknown, signal: AbortSignal) => Promise<Payload>

// A task write is bound to the control generation observed in this conversation.
export function liveTools(gateway: AgentGateway, executor: PlanExecutor, emit: (value: Payload) => void): LiveTool {
  let observed: RcStatus | undefined
  return async (name, args, signal) => {
    if (!object(args)) throw Error('语音工具参数无效。')
    signal.throwIfAborted()
    if (name === 'robot_status' && !Object.keys(args).length) {
      observed = undefined
      const snapshot = await discoverCapabilities(gateway)
      signal.throwIfAborted()
      observed = snapshot.status
      return { state: observed.state, control_owner: observed.control_owner, policy: observed.policy,
        instances: snapshot.policy_commands.policies.filter(row => row.loaded).map(row => ({
          instance_id: row.instance_id, can_change_task: row.runnable && row.commands.some(c => c.name === 'switch-task'),
        })) }
    }
    if (name !== 'change_task' || Object.keys(args).length !== 2 || typeof args.instance_id !== 'string' ||
        typeof args.task_english !== 'string') throw Error('不支持该语音工具或参数。')
    const task = args.task_english.trim()
    if (!/[A-Za-z]/.test(task) || /\p{Script=Han}/u.test(task) || /[\x00-\x1f\x7f]/.test(task) || task.length > 4000)
      throw Error('请先把完整任务翻译成英文，再提交给策略。')
    if (!observed) throw Error('请先查询机器人状态，确认当前实例。')
    const expected = observed
    observed = undefined
    let snapshot = await discoverCapabilities(gateway, expected)
    const change = { name: 'policy_command', arguments: { instance_id: args.instance_id, command: 'switch-task', args: [task] } }
    // Check target and command before taking ownership. Check again after take.
    let prepared = prepareToolCall(change, snapshot)
    if (snapshot.status.control_owner !== 'mcp') {
      const take = prepareToolCall({ name: 'take', arguments: {} }, snapshot)
      const receipt = await executor.runTool(take, snapshot.status, emit, signal)
      snapshot = await discoverCapabilities(gateway, receipt.control)
      prepared = prepareToolCall(change, snapshot)
    }
    const result = await executor.runTool(prepared, snapshot.status, emit, signal)
    return { instance_id: args.instance_id, task_english: task, status: result.payload.status,
      operation_id: result.payload.operation_id, state: result.control.state, control_owner: result.control.control_owner }
  }
}
