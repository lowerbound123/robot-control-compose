<script setup lang="ts">
import CameraTile from '@/components/CameraTile.vue'
import { computed, nextTick, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { FontAwesomeIcon as Icon } from '@fortawesome/vue-fontawesome'
import ControlIcon from '@/components/ControlIcon.vue'
import { faArrowLeft } from '@fortawesome/free-solid-svg-icons'
import { cameras, type CameraId } from '@/lib/camera/types'
import { previewState, useCameraStore } from '@/stores/camera'
import { useControlStore } from '@/stores/control'

const props = defineProps<{ immersive: boolean }>()
const gallery = ref<HTMLElement>()
const control = useControlStore()
const stream = useCameraStore()
const route = useRoute()
const selected = computed(() => cameras.find(camera => camera.camera === route.params.camera))
const shown = computed(() => selected.value ? [selected.value] : cameras)
const live = computed(() => cameras.filter(({ camera }) =>
  previewState(control.connected, control.cameras[camera]?.state, stream.state[camera]) === 'live').length)
const grid = ref(false)
const normalFocus = ref(false)
const immersiveFocus = ref(true)
const focus = computed({
  get: () => props.immersive ? immersiveFocus.value : normalFocus.value,
  set: value => {
    if (props.immersive) immersiveFocus.value = value
    else normalFocus.value = value
  },
})
const primary = ref<CameraId>('head')
const featured = computed(() => !selected.value && focus.value)
// Animate only the visible previews. The canvases stay bound to their live feeds.
function frames() {
  return Array.from(gallery.value?.querySelectorAll<HTMLElement>('.camera-frame') ?? [])
}
watch([focus, primary, selected, () => props.immersive], async () => {
  if (!gallery.value || matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const previous = new Map(frames().map(frame => [frame.dataset.view, frame.getBoundingClientRect()]))
  await nextTick()
  for (const frame of frames()) {
    const before = previous.get(frame.dataset.view)
    frame.getAnimations().forEach(animation => animation.cancel())
    const after = frame.getBoundingClientRect()
    if (!after.width || !after.height) continue
    const from = before ? {
      transform: `translate(${before.left - after.left}px, ${before.top - after.top}px) scale(${before.width / after.width})`,
    } : { transform: 'scale(.98)', opacity: 0 }
    frame.animate([from, { transform: 'none', opacity: 1 }],
      { duration: 270, easing: 'cubic-bezier(.22,.8,.25,1)' })
  }
})
</script>

<template>
  <div class="view-heading">
    <div class="view-title">
      <RouterLink v-if="selected" to="/monitor" class="icon-action" aria-label="返回三路监控"><Icon :icon="faArrowLeft" /></RouterLink>
      <h1>{{ selected ? selected.label + '相机' : '实时监控' }}</h1>
      <span v-if="!selected" class="count" :class="{ incomplete: live < cameras.length }">{{ live }} / 3 在线</span>
    </div>
    <div class="view-tools">
      <button class="tool-button" :aria-pressed="grid" title="切换构图辅助线，不影响导出" aria-label="构图辅助线" @click="grid = !grid">
        <ControlIcon name="guides" /><span class="tool-label">辅助线</span>
      </button>
      <div v-if="!selected" class="segmented" role="group" aria-label="画面布局">
        <button :aria-pressed="!focus" aria-label="三路并排" title="三路并排" @click="focus = false"><ControlIcon name="equal" /></button>
        <button :aria-pressed="focus" aria-label="主次布局" title="主次布局" @click="focus = true"><ControlIcon name="focus" /></button>
      </div>
      <div v-else class="segmented" aria-label="切换相机">
        <RouterLink v-for="item in cameras" :key="item.camera" :to="'/monitor/' + item.camera">{{ item.label }}</RouterLink>
      </div>
      <slot name="monitorMode" />
    </div>
  </div>
  <slot />
  <div class="camera-stage">
    <section ref="gallery" class="camera-grid" :class="{ 'camera-single': selected, 'camera-focus': featured }"
      :aria-label="selected ? selected.label + '相机监控' : '三路相机监控'">
      <CameraTile v-for="item in shown" :key="item.camera" v-bind="item" :enlarged="!!selected" :grid="grid"
        :featured="featured" :primary="featured && primary === item.camera" @pin="primary = item.camera"
        :active="control.connected" :status="control.cameras[item.camera]" />
    </section>
  </div>
</template>
