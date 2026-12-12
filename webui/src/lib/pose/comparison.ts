import type { PoseStatus } from './history'
import { channels, type PoseMode } from './window'

export type ArmFilter = 'both' | 'left' | 'right'
export type PoseReference = { time: number; values: NonNullable<PoseStatus['values']> }

export function feedbackCsv(mode: PoseMode, arm: ArmFilter, sample: PoseReference, reference?: PoseReference) {
  const rows = [['反馈时间', '手臂', '通道', '单位', '反馈值', '参考时间', '参考值', '差值']]
  const specs = channels(mode)
  const stamp = new Date(sample.time).toISOString()
  const start = reference && new Date(reference.time).toISOString()
  sample.values[mode].forEach((value, i) => {
    const left = i < 7
    if (arm !== 'both' && left !== (arm === 'left')) return
    const spec = specs[i % 7]
    const baseline = reference?.values[mode][i]
    rows.push([stamp, left ? '左臂' : '右臂', spec.label, spec.unit, String(value), start || '',
      baseline === undefined ? '' : String(baseline), baseline === undefined ? '' : String(value - baseline)])
  })
  return '\uFEFF' + rows.map(row => row.join(',')).join('\r\n') + '\r\n'
}
