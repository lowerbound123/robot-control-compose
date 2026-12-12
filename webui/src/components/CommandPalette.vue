<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ControlIcon from './ControlIcon.vue'

const props = defineProps<{ direct: boolean; draft: string; ready: boolean }>()
const emit = defineEmits<{ edit: [text?: string] }>()
const route = useRoute()
const router = useRouter()
const dialog = ref<HTMLDialogElement>()
const search = ref<HTMLInputElement>()
const query = ref('')
const active = ref(0)
type Item = {
  icon: 'info' | 'target' | 'record' | 'layers' | 'camera' | 'waveform'
  label: string
  text?: string
  path?: string
}
const shortcuts = computed<Item[]>(() => {
  if (!props.ready) return []
  if (props.direct) return [
    { icon: 'info', label: '运行状态', text: 'status' },
    { icon: 'layers', label: '连接状态', text: 'connector status' },
    { icon: 'record', label: '录制状态', text: 'record status' },
  ]
  const pose = route.meta.section === 'joints' ? '关节' : '末端'
  return [
    { icon: 'info', label: '运行状态', text: '请查询当前策略、控制权和运行状态。' },
    { icon: 'target', label: pose + '反馈', text: '请查询双臂当前的' + pose + '位姿，按左右臂列出数值和单位。' },
    { icon: 'record', label: '录制状态', text: '请查询 RC 录制状态和已写入样本数。' },
    { icon: 'layers', label: '可用策略', text: '请列出可用策略，并标明当前加载的实例。' },
  ]
})
const pages: Item[] = [
  { icon: 'camera', label: '实时监控', path: '/monitor' },
  { icon: 'waveform', label: '关节位姿', path: '/joints' },
  { icon: 'target', label: '末端位姿', path: '/eef' },
]
const items = computed<Item[]>(() => {
  const term = query.value.trim().toLowerCase()
  const results = [...shortcuts.value, ...pages].filter(item => item.path !== route.path
    && (item.label + (item.text ?? '')).toLowerCase().includes(term))
  if (term) results.push({ icon: 'waveform', label: '使用原文「' + query.value.trim() + '」', text: query.value })
  else if (props.draft || !props.ready) results.unshift({ icon: 'waveform', label: props.draft ? '继续编辑草稿' : '打开输入框' })
  else results.push({ icon: 'waveform', label: '打开输入框' })
  return results
})
function reset() {
  active.value = 0
  dialog.value?.querySelector('[role=listbox]')?.scrollTo(0, 0)
}
watch(items, reset)
function show() {
  query.value = ''
  reset()
  dialog.value?.showModal()
  search.value?.focus()
}
function close() {
  dialog.value?.close()
  // With no previous focus target, Chromium can direct the next key to the hidden search field.
  search.value?.blur()
}
function choose(item: Item) {
  close()
  if (item.path) void router.push(item.path)
  else emit('edit', item.text)
}
function keydown(event: KeyboardEvent) {
  if (event.isComposing || event.metaKey || event.ctrlKey || event.altKey) return
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
  } else if (event.key === 'Enter') {
    event.preventDefault()
    if (!event.repeat) choose(items.value[active.value])
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const count = items.value.length
    active.value = (active.value + (event.key === 'ArrowDown' ? 1 : -1) + count) % count
    nextTick(() => dialog.value?.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' }))
  }
}
watch(() => route.path, close)
defineExpose({ show, close })
</script>

<template>
  <dialog ref="dialog" class="palette panel" aria-label="指令面板" @click.self="close" @cancel.prevent="close">
    <div class="palette-field">
      <ControlIcon name="search" />
      <input ref="search" v-model="query" role="combobox" aria-expanded="true" aria-controls="palette-results"
        aria-label="搜索指令和页面" :aria-activedescendant="'choice-' + active" autocomplete="off" maxlength="4000"
        :placeholder="direct ? '搜索或输入 TUI 命令' : '搜索指令或向 Sage 提问'" @keydown="keydown" />
      <button type="button" aria-label="关闭指令面板" @click="close">Esc</button>
    </div>
    <ul id="palette-results" role="listbox" aria-label="可选操作">
      <li v-for="(item, i) in items" :id="'choice-' + i" :key="i" role="option"
        :aria-selected="active === i" @mousemove="active = i" @click="choose(item)">
        <ControlIcon :name="item.icon" />
        <span>{{ item.label }}</span>
        <small>{{ item.path ? '前往页面' : !item.text ? '编辑' : draft ? '替换草稿' : '填入草稿' }}</small>
        <ControlIcon v-if="active === i" name="enter" />
      </li>
    </ul>
    <div class="palette-note">
      <span>{{ direct ? '直接命令' : 'Sage' }} · 填入后需手动发送</span>
      <span>↑ ↓ 选择　↵ 确认</span>
    </div>
  </dialog>
</template>
