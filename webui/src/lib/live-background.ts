import { object, type AgentGateway } from './agent-capabilities'
import { activityLabels, activityReceipt, activityTitles, isActive, type Activity, type useAgentActivity } from './agent-activity'
import { PlanExecutor, ToolRejectedError, type Payload } from './commands'
import { liveTools, type LiveTool } from './live-tools'
import { audit, type AuditSink } from './session-log'

type Options = {
  gateway: AgentGateway; executor: PlanExecutor; activity: ReturnType<typeof useAgentActivity>; observer: AuditSink
  lockWrite(): void; releaseWrite(): void; persist(): void
  feedback(message: string, failed: boolean): void
}

export function backgroundLiveTools(options: Options): LiveTool {
  const { gateway, executor, activity, observer } = options
  // Discovery and control proofs belong to the backend workflow that obtained them.
  const delegates = new Map<string, ReturnType<typeof liveTools>>()
  return async (name, args, signal, delegation = 'default', notify) => {
    signal.throwIfAborted()
    if (!object(args)) throw Error('语音工具参数无效。')
    if (name === 'background_status') {
      const id = args.job_id
      if (Object.keys(args).some(k => k !== 'job_id') || (id != null && !Number.isInteger(id))) throw Error('任务编号无效。')
      const rows = activity.rows.value.filter(row => id == null ? row.tool !== 'backend_response' : row.id === id)
      const pending = (row: Activity) => isActive(row) || row.state === 'unknown'
      return { jobs: [...rows.filter(pending), ...rows.filter(row => !pending(row))].slice(0, 20)
        .map(({ id, tool, target, state, operationId, detail }) => ({ job_id: id, tool, target, status: state, operation_id: operationId, detail })) }
    }

    let run = delegates.get(delegation)
    if (!run) {
      run = liveTools(gateway, executor, options.persist, observer)
      delegates.set(delegation, run)
    }
    const { wait_for_completion, ...params } = args
    if (wait_for_completion !== undefined && (typeof wait_for_completion !== 'boolean' || !['change_task','mcp_call'].includes(name)))
      throw Error('等待参数无效。')
    const tool = name === 'mcp_call' && typeof params.name === 'string' ? params.name : name
    let target = params
    if (name === 'mcp_call' && typeof params.arguments_json === 'string') {
      try { const value: unknown = JSON.parse(params.arguments_json); if (object(value)) target = value } catch { /* Validated by liveTools. */ }
    }
    const row = activity.begin('语音', tool, target)
    const work = new AbortController()
    const abort = () => work.abort()
    signal.addEventListener('abort', abort, { once: true })
    let locked = false, background = false
    let take: Activity | undefined
    let acknowledge!: (value: Payload) => void
    const accepted = new Promise<Payload>(resolve => { acknowledge = resolve })
    const done = run(name, params, work.signal, {
      lockWrite() {
        if (!locked) { options.lockWrite(); locked = true }
      },
      receipt(step, value) {
        const prerequisite = name === 'change_task' && step === 'take'
        if (prerequisite && !take) take = activity.begin('语音', 'take')
        const entry = prerequisite && take ? take : row
        activityReceipt(entry, value, executor.pendingRunId)
        if (prerequisite || typeof value.operation_id !== 'string') return
        // Only receipt tracking remains for this submitted target. Hanging up must not lose its result.
        signal.removeEventListener('abort', abort)
        if (background || wait_for_completion || (tool === 'take' && wait_for_completion !== false) || !['queued','running'].includes(String(value.status))) return
        background = true
        audit(observer, 'live.work.accepted', { tool, status: row.state })
        options.feedback(`后台任务 #${row.id} 已受理 · ${tool}`, false)
        acknowledge({ background: true, job_id: row.id, operation_id: row.operationId, status: row.state, tool })
      },
    }).then(result => {
      if (result.shutdown_accepted) row.state = 'unknown'
      else if (!['failed','cancelled','terminated'].includes(row.state)) row.state = 'succeeded'
      if (name === 'change_task' && row.state === 'succeeded')
        row.detail = result.state === 'paused' ? '任务描述已更新，策略保持暂停。' : '任务描述已更新。'
      const message = name === 'change_task' ? `已修改 ${result.instance_id} 的任务 · ${result.task_english}`
        : name === 'robot_status' ? '已查询机器人状态' : `${tool} · ${activityLabels[row.state]}`
      options.feedback(message, false)
      return result
    }).catch((error: unknown) => {
      const detail = error instanceof Error ? error.message : '语音工具执行失败。'
      const uncertain = locked && (executor.uncertainSubmission || !!executor.unresolvedOperation || (!!row.operationId && !(error instanceof ToolRejectedError)))
      const failedRow = take && !['succeeded','failed','cancelled'].includes(take.state) ? take : row
      if (!['failed','cancelled'].includes(failedRow.state)) failedRow.state = uncertain ? 'unknown' : work.signal.aborted ? 'cancelled' : 'failed'
      if (failedRow !== row) row.state = 'cancelled'
      row.detail = detail.slice(0, 240)
      options.feedback(detail, true)
      throw error
    }).finally(() => {
      signal.removeEventListener('abort', abort)
      if (locked) options.releaseWrite()
      options.persist()
      if (background) {
        audit(observer, 'live.work.finished', { tool, status: row.state })
        if (!signal.aborted) {
          const outcome = row.state === 'succeeded' && name === 'change_task' ? row.detail : activityLabels[row.state]
          notify?.(`后台任务 ${row.id}，${activityTitles[tool] ?? tool}：${outcome}`)
        }
      }
    })
    return Promise.race([done, accepted])
  }
}
