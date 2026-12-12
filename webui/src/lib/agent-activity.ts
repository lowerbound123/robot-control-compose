import { reactive, ref } from 'vue'
import type { Payload } from './commands'

export const activityLabels = {
  starting: '处理中', queued: '已受理', running: '执行中', succeeded: '已完成',
  failed: '失败', cancelled: '已取消', terminated: '已终止', unknown: '待确认',
}
export const activityTitles: Record<string, string> = {
  backend_response: '后台分析请求',
  robot_status: '查询机器人状态', mcp_catalog: '查询工具目录', change_task: '修改策略任务', take: '接管控制',
  status: '运行状态', state: '设备反馈', policies: '策略列表', props: '设备参数', record: 'RC 录制',
  policy_config: '策略配置', policy_commands: '策略能力', show: '读取配置', help: '命令帮助',
  connector_profiles: '连接配置', switch_connector: '切换连接', get_policy_result: '查询任务结果',
  return_and_wait: '归还控制并等待任务', get_operation: '查询回执',
  return: '归还控制', camera_snapshot: '查看相机画面', policy_command: '执行策略命令', command: '执行控制指令',
}
export type ActivityState = keyof typeof activityLabels
export type Activity = {
  id: number; source: '语音' | '文字'; tool: string; target: string; startedAt: number
  state: ActivityState; operationId?: string; runId?: string; detail?: string
}
export function isActive(row: Activity) { return ['starting', 'queued', 'running'].includes(row.state) }

export function useAgentActivity() {
  const rows = ref<Activity[]>([])
  let next = 0
  function begin(source: Activity['source'], tool: string, args: Payload = {}) {
    // Show the operation and its target, without rendering transcripts, snapshots or configuration values.
    const target = [args.instance_id, args.command, args.scope, args.action,
      tool === 'command' && typeof args.line === 'string' ? args.line.trim().split(/\s+/)[0] : undefined]
      .filter((v): v is string => typeof v === 'string').join(' · ').slice(0, 160)
    const row = reactive<Activity>({ id: ++next, source, tool, target, startedAt: Date.now(), state: 'starting' })
    rows.value.unshift(row)
    let completed = 0
    rows.value = rows.value.filter(r => isActive(r) || r.state === 'unknown' || ++completed <= 100)
    return row
  }
  return { rows, begin }
}

export function activityReceipt(row: Activity, value: Payload, runId?: string | null) {
  if (typeof value.operation_id !== 'string') return
  row.operationId = value.operation_id
  if (runId) row.runId = runId
  if (['queued', 'running', 'succeeded', 'failed', 'cancelled'].includes(String(value.status)))
    row.state = value.status as ActivityState
  if (row.state === 'succeeded' && (value.result as Payload | undefined)?.outcome === 'terminated') row.state = 'terminated'
  if (row.state === 'succeeded' || row.state === 'terminated') row.detail = undefined
  if (row.state === 'failed' || row.state === 'cancelled')
    row.detail = String(value.error || value.reason || activityLabels[row.state]).slice(0, 240)
}
