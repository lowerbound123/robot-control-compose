<script setup lang="ts">
import { computed, ref } from 'vue'
import { FontAwesomeIcon as Icon } from '@fortawesome/vue-fontawesome'
import { faXmark } from '@fortawesome/free-solid-svg-icons'
import ControlIcon from './ControlIcon.vue'
import { useControlStore } from '@/stores/control'
import { cameras } from '@/lib/camera/types'

defineProps<{ compact: boolean }>()
const control = useControlStore()
const dialog = ref<HTMLDialogElement>()
function show() { dialog.value?.showModal() }
defineExpose({ show })
const state = computed(() => control.connected ? control.status : null)
const connector = computed(() => state.value?.connector as { phase?: string; profile?: string; connected?: boolean; error?: string } | undefined)
const recording = computed(() => state.value?.recording as { state?: string; samples_written?: number; error?: string } | undefined)
const labels: Record<string, string> = {
  running: '运行中', paused: '已暂停', idle: '空闲', reconnecting: '重连中', starting: '启动中', stopping: '停止中', stopped: '已停止',
  fault: '故障', connector_fault: '设备故障', recording: '录制中', ready: '就绪', connecting: '连接中', failed: '失败',
}
const describe = (value?: string) => value ? labels[value] || value : '—'
const metrics = computed(() => {
  const s = state.value
  const rec = recording.value?.state
  return [
    { label: '运行状态', shortLabel: '', value: s ? describe(s.state) : '未连接',
      tone: !s || s.state.includes('fault') ? 'danger' : s.state === 'paused' ? 'amber' : s.state === 'running' ? 'green' : '' },
    { label: '当前策略', value: s ? String(s.policy || '未加载') : '—' },
    { label: '控制权', value: s?.returning ? '归还中' : s?.control_owner === 'policy' ? '策略' : s?.control_owner === 'mcp' ? 'MCP' : '—' },
    { label: '动作队列', value: typeof s?.queue_remaining === 'number' ? s.queue_remaining + ' 条' : '—' },
    { label: 'RC 录制', shortLabel: 'RC', value: rec === 'idle' ? '未录制' : describe(rec),
      tone: rec === 'recording' || recording.value?.error ? 'danger' : '' },
  ]
})
</script>

<template>
  <button v-if="!compact" class="metrics" title="查看运行详情" aria-label="查看运行详情" aria-haspopup="dialog" @click="show">
    <span v-for="metric in metrics" :key="metric.label" class="metric" :data-tone="metric.tone">
      <small v-if="metric.shortLabel !== ''">{{ metric.shortLabel ?? metric.label }}</small>
      <strong :title="metric.value">{{ metric.value }}</strong>
    </span>
    <ControlIcon name="info" />
  </button>
  <p v-if="control.connectionError || connector?.error || recording?.error" class="runtime-error" role="alert">
    {{ control.connectionError || connector?.error || recording?.error }}
  </p>
  <dialog ref="dialog" class="runtime-dialog panel" aria-labelledby="runtime-title" @click.self="dialog?.close()">
    <div>
      <header class="panel-heading"><h2 id="runtime-title">运行详情</h2>
        <button aria-label="关闭运行详情" class="icon-action" @click="dialog?.close()"><Icon :icon="faXmark" /></button>
      </header>
      <dl class="facts">
        <div v-for="metric in metrics" :key="metric.label"><dt>{{ metric.label }}</dt><dd>{{ metric.value }}</dd></div>
        <div><dt>连接器</dt><dd><template v-if="connector?.profile">{{ connector.profile }} · </template>{{ describe(connector?.phase) }}</dd></div>
        <div><dt>已消费目标</dt><dd>{{ state?.consumed ?? '—' }}</dd></div>
        <div><dt>配置版本</dt><dd>{{ state?.config_version ?? '—' }}</dd></div>
        <div><dt>录制样本</dt><dd>{{ recording?.samples_written ?? '—' }}</dd></div>
        <div><dt>运行 ID</dt><dd>{{ state?.run_id || '—' }}</dd></div>
      </dl>
      <h3>相机传输</h3>
      <table><thead><tr><th>视角</th><th>源帧率</th><th>输出帧率</th><th>帧龄</th></tr></thead>
        <tbody><tr v-for="{ camera, label } in cameras" :key="camera">
          <td>{{ label }}</td>
          <td>{{ state ? control.cameras[camera]?.source_fps?.toFixed(1) ?? '—' : '—' }}</td>
          <td>{{ state ? control.cameras[camera]?.output_fps?.toFixed(1) ?? '—' : '—' }}</td>
          <td>{{ state && control.cameras[camera]?.frame_age_s != null ? Math.round(control.cameras[camera].frame_age_s! * 1000) + ' ms' : '—' }}</td>
        </tr></tbody>
      </table>
      <p>帧率单位为 fps。网页视频缓存在本机，与 RC 录制独立。</p>
    </div>
  </dialog>
</template>
