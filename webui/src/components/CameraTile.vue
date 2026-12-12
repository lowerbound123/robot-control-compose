<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { FontAwesomeIcon as Icon } from '@fortawesome/vue-fontawesome'
import ControlIcon from './ControlIcon.vue'
import { faSpinner, faVideo } from '@fortawesome/free-solid-svg-icons'
import { previewState, useCameraStore } from '@/stores/camera'
import { downloadBlob, fileTime } from '@/lib/download'
import type { CameraId } from '@/lib/camera/types'
import type { CameraStatus } from '@/stores/control'

const props = defineProps<{ camera: CameraId; label: string; status?: CameraStatus; active: boolean; enlarged: boolean;
  grid: boolean; featured: boolean; primary: boolean }>()
defineEmits<{ pin: [] }>()
const stream = useCameraStore(), canvas = ref<HTMLCanvasElement>()
const recording = computed(() => stream.state[props.camera])
const state = computed(() => previewState(props.active, props.status?.state, recording.value))
const stateLabel = computed(() => ({ live: '实时', stale: '画面已过期', waiting: '等待图像', idle: '等待图像', error: '图像异常', offline: '未连接', closed: '已关闭' }[state.value] || '等待图像'))
const duration = computed(() => {
  const seconds = Math.floor(recording.value.frames / 30)
  return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':')
})
const caption = ref<HTMLElement>()
const toolsOpen = ref(false)
watch(toolsOpen, (open, _, onCleanup) => {
  if (!open) return
  const dismiss = (event: Event) => {
    if (!caption.value?.contains(event.target as Node)) toolsOpen.value = false
  }
  document.addEventListener('pointerdown', dismiss)
  onCleanup(() => document.removeEventListener('pointerdown', dismiss))
})
function closeTools(event: KeyboardEvent) {
  if (!toolsOpen.value) return
  event.preventDefault()
  toolsOpen.value = false
  caption.value?.querySelector<HTMLButtonElement>('.camera-more')?.focus()
}
const captureError = ref('')
function snapshot() {
  if (!canvas.value || !recording.value.ready || state.value !== 'live') return
  captureError.value = ''
  const name = 'robot-control-' + props.camera + '-' + fileTime() + '.png'
  canvas.value.toBlob(blob => {
    if (!blob) { captureError.value = '快照生成失败，请重试'; return }
    try { downloadBlob(blob, name) }
    catch { captureError.value = '快照下载失败，请重试' }
  }, 'image/png')
}
onMounted(() => stream.bind(props.camera, canvas.value!))
onBeforeUnmount(() => stream.bind(props.camera, null))
</script>

<template>
  <figure class="camera-tile" :data-primary="primary" :data-camera="camera" :data-recorded-frames="recording.frames"
    :data-pending-frames="recording.pendingFrames" :data-recorded-bytes="recording.bytes">
    <div class="camera-frame" :data-view="camera" :class="{ 'with-grid': grid }">
      <canvas ref="canvas" width="640" height="480" :aria-label="label + '实时画面'" role="img"
        :data-testid="'camera-' + camera" :data-ready="recording.ready" :data-sequence="recording.sequence" />
      <div v-if="!recording.ready" class="camera-empty">
        <Icon :icon="faVideo" /><span>{{ active ? '等待相机画面' : '等待 RC 连接' }}</span>
      </div>
      <div v-else-if="state !== 'live'" class="frame-warning">{{ stateLabel }} · 最后画面</div>
      <RouterLink v-if="!enlarged" class="camera-open" :to="'/monitor/' + camera" aria-hidden="true" tabindex="-1" />
    </div>
    <figcaption ref="caption" class="camera-caption" @keydown.esc="closeTools">
      <div class="camera-info">
        <div class="camera-name">
          {{ label }}
          <span class="camera-state" :data-state="state" :title="stateLabel">
            <span class="status-dot" /><span :class="{ 'sr-only': state === 'live' }">{{ stateLabel }}</span>
          </span>
          <span v-if="primary" class="primary-label">主画面</span>
        </div>
        <div class="camera-meta">
          <span class="resolution">640 × 480</span>
          <span v-if="state === 'live'" title="输出帧率">{{ status?.output_fps?.toFixed(1) ?? '—' }} fps</span>
          <span v-else-if="state === 'stale'">{{ status?.frame_age_s?.toFixed(1) }} 秒前</span>
          <span class="recording-meta" title="本页视频时长 · 30 fps">{{ duration }}</span>
        </div>
      </div>
      <button type="button" class="icon-action camera-more" :aria-expanded="toolsOpen"
        :aria-label="label + '画面操作'" @click="toolsOpen = !toolsOpen">
        <ControlIcon name="more" />
      </button>
      <div class="camera-actions" @click="toolsOpen = false">
        <button v-if="featured && !primary" class="icon-action pin" :aria-label="'将' + label + '设为主画面'" title="设为主画面" @click="$emit('pin')">
          <ControlIcon name="pin" />
        </button>
        <button class="icon-action" :disabled="!recording.ready || state !== 'live'" :aria-label="'保存' + label + '快照'" title="保存原始画面为 PNG" @click="snapshot">
          <ControlIcon name="camera" />
        </button>
        <button class="icon-action" :disabled="!recording.frames || recording.exporting" :aria-label="'导出' + label + '视频'"
          :title="'下载本次网页会话的' + label + '视频 · 30 fps'" @click="stream.download(camera)">
          <Icon v-if="recording.exporting" :icon="faSpinner" spin /><ControlIcon v-else name="download" />
        </button>
        <RouterLink v-if="!enlarged" class="icon-action camera-zoom" :to="'/monitor/' + camera" :aria-label="'放大' + label + '画面'" :title="'放大' + label + '画面'">
          <ControlIcon name="expand" />
        </RouterLink>
      </div>
    </figcaption>
    <div class="camera-notices">
      <p v-if="captureError || recording.downloadError || recording.error" class="camera-error" aria-live="polite">{{ captureError || recording.downloadError || recording.error }}</p>
      <p v-if="recording.streamError || status?.error" class="camera-error">{{ recording.streamError || status?.error }}</p>
    </div>
  </figure>
</template>
