import { discoverCapabilities, object, prepareToolCall, type AgentGateway, type CapabilitySnapshot } from './agent-capabilities'
import { sameControl, PlanExecutor, type Payload, type RcStatus } from './commands'
import { audit, type AuditSink } from './session-log'
import { compactToolResult } from './agent-prompt'

export type LiveTool = (name: string, args: unknown, signal: AbortSignal, delegation?: string, notify?: (message: string) => void) => Promise<Payload>
export type LiveHooks = {
  lockWrite(): void
  receipt(tool: string, value: Payload): void
}

function englishTask(value: string) {
  const task = value.trim()
  if (!/[A-Za-z]/.test(task) || /\p{Script=Han}/u.test(task) || /[\x00-\x1f\x7f]/.test(task) || task.length > 4000)
    throw Error('请先把完整任务翻译成英文，再提交给策略。')
  return task
}

// Send the selected connector source to Live, never the surrounding device configuration.
async function connectionSummary(gateway: AgentGateway, snapshot: CapabilitySnapshot, signal: AbortSignal) {
  const connection = snapshot.status.connector
  if (!object(connection)) return null
  const profile = typeof connection.profile === 'string' ? connection.profile : null
  let source: unknown
  const tool = profile ? 'connector_profiles' : 'show'
  if (snapshot.tools.some(t => t.name === tool && t.annotations?.readOnlyHint === true)) {
    const data = await gateway.call(tool, profile ? {} : { scope: 'rc' }, undefined, signal).catch(() => ({} as Payload))
    signal.throwIfAborted()
    if (profile) {
      if (Array.isArray(data.result)) source = data.result.find(row => object(row) && row.valid === true && row.name === profile)?.source
    } else if (object(data.robot) && typeof data.robot.connector === 'string' && object(data.connectors)) {
      const selected = data.connectors[data.robot.connector]
      if (object(selected)) source = selected.source
    }
    const current = await gateway.status()
    if (!sameControl(snapshot.status, current) || !object(current.connector)
        || current.connector.generation !== connection.generation || current.connector.profile !== connection.profile
        || current.connector.connected !== connection.connected || current.connector.phase !== connection.phase)
      throw Error('获取工程上下文时 RC 状态已变化，请重新查询。')
  }
  return { profile, configured_source: typeof source === 'string' ? source : null,
    connected: typeof connection.connected === 'boolean' ? connection.connected : null,
    phase: typeof connection.phase === 'string' ? connection.phase : null }
}

// A task write is bound to the control generation observed in this conversation.
export function liveTools(gateway: AgentGateway, executor: PlanExecutor, emit: (value: Payload) => void, observer?: AuditSink) {
  let observed: RcStatus | undefined
  let revision = 0
  function receiptsFor(tool: string, hooks?: LiveHooks) {
    let lastStatus: string | undefined
    return (value: Payload) => {
      hooks?.receipt(tool, value)
      if (typeof value.operation_id === 'string' && typeof value.status === 'string' && value.status !== lastStatus) {
        lastStatus = value.status
        const status = ['queued', 'running', 'succeeded', 'failed', 'cancelled'].includes(lastStatus) ? lastStatus : 'unknown'
        audit(observer, 'live.rc.receipt', { tool, status })
      }
      emit(value)
    }
  }
  return async (name: string, args: unknown, signal: AbortSignal, hooks?: LiveHooks): Promise<Payload> => {
    if (!object(args)) throw Error('语音工具参数无效。')
    signal.throwIfAborted()
    const turn = ++revision
    const remember = (status: RcStatus) => { if (turn === revision) observed = status }
    if (name === 'mcp_catalog') {
      observed = undefined
      if (Object.keys(args).some(key => key !== 'name') || (args.name != null && typeof args.name !== 'string')) throw Error('工具名无效。')
      const snapshot = await discoverCapabilities(gateway)
      signal.throwIfAborted()
      const tool = snapshot.tools.find(t => t.name === args.name)
      if (args.name != null && !tool) throw Error('该工具未向助手开放。')
      remember(snapshot.status)
      if (tool) return { name: tool.name, description: tool.description, parameters: tool.inputSchema }
      return { instructions: snapshot.instructions, tools: snapshot.tools.map(t => ({
        name: t.name, description: t.description?.slice(0, 300), read_only: t.annotations?.readOnlyHint,
      })) }
    }
    if (name === 'mcp_call') {
      if (!observed) throw Error('请先用 mcp_catalog 获取当前工具目录。')
      if (Object.keys(args).length !== 2 || typeof args.name !== 'string' || typeof args.arguments_json !== 'string')
        throw Error('MCP 调用需要工具名和 JSON 参数。')
      const params: unknown = JSON.parse(args.arguments_json)
      if (!object(params)) throw Error('MCP 参数必须是 JSON 对象。')
      const expected = observed
      observed = undefined
      const snapshot = await discoverCapabilities(gateway, expected)
      const prepared = prepareToolCall({ name: args.name, arguments: params }, snapshot)
      if (prepared.name === 'policy_command' && params.command === 'switch-task' && Array.isArray(params.args)
          && params.args.length === 1 && typeof params.args[0] === 'string') englishTask(params.args[0])
      signal.throwIfAborted()
      audit(observer, 'live.mcp.called', { tool: prepared.name })
      if (!prepared.readOnly) hooks?.lockWrite()
      // Each overlapping read has its own generation guard and cannot clear a writer's pending receipt.
      const runner = prepared.readOnly && (executor.busy || !executor.unresolvedOperation) ? new PlanExecutor(gateway) : executor
      const result = await runner.runTool(prepared, snapshot.status, receiptsFor(prepared.name, hooks), signal, true)
      if (!result.shutdownAccepted) remember(result.control)
      if (prepared.readOnly) audit(observer, 'live.rc.result', { tool: prepared.name, status: 'succeeded' })
      return { tool: prepared.name, result: compactToolResult(result.payload),
        ...(result.shutdownAccepted ? { shutdown_accepted: true } : {}) }
    }
    if (name === 'robot_status' && !Object.keys(args).length) {
      observed = undefined
      const snapshot = await discoverCapabilities(gateway)
      const connector = await connectionSummary(gateway, snapshot, signal)
      signal.throwIfAborted()
      remember(snapshot.status)
      audit(observer, 'live.rc.result', { tool: 'robot_status', status: 'succeeded' })
      return { project: 'robot-control-compose', state: snapshot.status.state, control_owner: snapshot.status.control_owner, policy: snapshot.status.policy,
        connector, frequency_hz: typeof snapshot.props.frequency_hz === 'number' ? snapshot.props.frequency_hz : null,
        installed_sources: (snapshot.policies.result as unknown[]).filter(object)
          .filter(row => row.valid === true && typeof row.id === 'string').map(row => row.id),
        instances: snapshot.policy_commands.policies.filter(row => row.loaded).map(row => ({
          instance_id: row.instance_id, source_id: row.source_id, description: typeof row.help === 'string' ? row.help.slice(0, 500) : '',
          can_change_task: row.runnable && row.commands.some(c => c.name === 'switch-task'),
        })) }
    }
    if (name !== 'change_task' || Object.keys(args).length !== 2 || typeof args.instance_id !== 'string' ||
        typeof args.task_english !== 'string') throw Error('不支持该语音工具或参数。')
    const task = englishTask(args.task_english)
    if (!observed) throw Error('请先查询机器人状态，确认当前实例。')
    const expected = observed
    observed = undefined
    let snapshot = await discoverCapabilities(gateway, expected)
    const change = { name: 'policy_command', arguments: { instance_id: args.instance_id, command: 'switch-task', args: [task] } }
    // Check target and command before taking ownership. Check again after take.
    let prepared = prepareToolCall(change, snapshot)
    hooks?.lockWrite()
    if (snapshot.status.control_owner !== 'mcp') {
      const take = prepareToolCall({ name: 'take', arguments: {} }, snapshot)
      const receipt = await executor.runTool(take, snapshot.status, receiptsFor('take', hooks), signal, true)
      snapshot = await discoverCapabilities(gateway, receipt.control)
      prepared = prepareToolCall(change, snapshot)
    }
    const result = await executor.runTool(prepared, snapshot.status, receiptsFor('policy_command', hooks), signal, true)
    return { instance_id: args.instance_id, task_english: task, status: result.payload.status,
      operation_id: result.payload.operation_id, state: result.control.state, control_owner: result.control.control_owner }
  }
}
