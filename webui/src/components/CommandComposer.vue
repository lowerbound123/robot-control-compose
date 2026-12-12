<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import CommandPalette from './CommandPalette.vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import ControlIcon from './ControlIcon.vue'
import { faStop, faTerminal, faChevronDown, faCircleCheck, faCircleExclamation, faSpinner } from '@fortawesome/free-solid-svg-icons'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useControlStore } from '@/stores/control'
import { requestedCameras } from '@/lib/camera-request'
import { cameras } from '@/lib/camera/types'
import { useDictation } from '@/lib/dictation'
import MicrophoneWaveform from './MicrophoneWaveform.vue'
import AiTranscript from './AiTranscript.vue'

const LiveVoice = defineAsyncComponent(() => import('./LiveVoice.vue'))
const control = useControlStore()
const input = ref('')
const inputLimit = 4000
const textarea = ref<InstanceType<typeof Textarea>>()
const liveActive = ref(false)
const { phase: dictationPhase, notice, toggle } = useDictation(input, inputLimit)
const dictating = computed(() => dictationPhase.value !== 'idle')
const dictationLabel = computed(() => ({
  idle: '语音转文字', starting: '取消听写', listening: '结束听写', stopping: '正在整理文字…',
})[dictationPhase.value])
const capture = shallowRef<{ analyser: AnalyserNode | null } | null>(null)
const expanded = ref(false)
const props = defineProps<{ immersive: boolean }>()
const emit = defineEmits<{ hide: [] }>()
const palette = ref<InstanceType<typeof CommandPalette>>()
const revealed = ref(false)
const needsDock = computed(() => dictating.value || liveActive.value || control.busy || control.showRecovery)
const dockVisible = computed(() => !props.immersive || revealed.value || needsDock.value)
const shortcutLabel = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'
watch(() => props.immersive, () => { revealed.value = false })
watch(() => control.message, () => { if (props.immersive) revealed.value = true })
watch(needsDock, active => {
  if (!active) return
  palette.value?.close()
  if (props.immersive) revealed.value = true
})
const attachments = computed(() => {
  if (!control.apiReady || control.directMode || !input.value.trim() || dictating.value || capture.value || control.busy) return ''
  const selected = requestedCameras(input.value)
  return cameras.filter(item => selected.includes(item.camera)).map(item => item.label).join('、')
})
function clearDraft() {
  input.value = ''
  focusInput()
}
function focusInput() {
  const element = textarea.value?.$el as HTMLTextAreaElement | undefined
  element?.focus()
}
async function editDraft(text?: string) {
  if (text !== undefined) input.value = text
  revealed.value = true
  await nextTick()
  focusInput()
}
function openPalette() {
  if (needsDock.value) return
  palette.value?.show()
}
defineExpose({ openPalette, needsDock })
function hideDock() {
  revealed.value = false
  emit('hide')
}
function shortcut(event: KeyboardEvent) {
  if (event.isComposing || event.defaultPrevented || event.altKey || event.repeat || document.querySelector('dialog[open]')) return
  const target = event.target as Element
  if (event.key === 'Escape' && props.immersive && revealed.value && !needsDock.value) {
    event.preventDefault()
    hideDock()
    return
  }
  if (target.closest?.('input,textarea,select,[contenteditable]') && target !== textarea.value?.$el) return
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !event.shiftKey && !needsDock.value) {
    event.preventDefault()
    openPalette()
  } else if (event.key === '/' && !event.ctrlKey && !event.metaKey && target !== textarea.value?.$el && !capture.value && !dictating.value) {
    event.preventDefault()
    void editDraft()
  }
}
onMounted(() => document.addEventListener('keydown', shortcut))
onBeforeUnmount(() => document.removeEventListener('keydown', shortcut))
function submit() {
  if (control.connected && control.inputReady && !dictating.value && !capture.value && input.value.trim() && !control.busy) {
    expanded.value = false
    void control.submit(input.value)
  }
}
function keydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
  event.preventDefault()
  if (!event.repeat) submit()
}
</script>

<template>
  <CommandPalette ref="palette" :direct="control.directMode" :draft="input" :ready="control.inputReady" @edit="editDraft" />
  <footer v-show="dockVisible" class="composer-area">
    <div class="composer-wrap">
      <div class="composer-feedback">
        <AiTranscript v-if="!control.directMode && control.history.length" v-show="!expanded" :entries="control.history" :current-message="control.message"
          v-model:collapsed="control.transcriptCollapsed" />
        <div v-if="control.message" class="execution-status" :data-error="control.failed" role="status" aria-live="polite">
          <FontAwesomeIcon :icon="control.busy ? faSpinner : control.showRecovery || control.failed ? faCircleExclamation : control.phase === 'cancelled' ? faStop : faCircleCheck" :spin="control.busy" />
          <span>{{ control.message }}</span>
          <Button v-if="control.details.length" variant="ghost" size="icon-sm" :aria-expanded="expanded" aria-label="展开操作回执" @click="expanded = !expanded">
            <FontAwesomeIcon :icon="faChevronDown" :class="{ 'rotate-180': expanded }" />
          </Button>
        </div>
        <div v-if="expanded && control.details.length" class="receipt-list" aria-label="操作回执">
          <pre v-for="(detail, index) in control.details" :key="index">{{ JSON.stringify(detail, null, 2) }}</pre>
        </div>
        <div v-if="control.showRecovery" class="recovery-row">
          <span>上一条操作需要确认</span>
          <Button v-if="control.unresolved" variant="outline" size="sm" :disabled="control.busy" @click="control.reconcile">查询原回执</Button>
          <Button v-if="control.uncertain" variant="outline" size="sm" :disabled="control.busy" @click="control.acknowledgeUnknown">已在 RC 核对，解除锁定</Button>
        </div>
      </div>
      <p v-if="attachments" class="attachment-note" aria-live="polite">发送时将向模型提供{{ attachments }}相机快照</p>
      <div class="composer-row" :class="{ 'has-live': control.liveReady }">
        <div class="composer-shell" :data-phase="control.phase">
          <div class="composer-halo" aria-hidden="true">
            <span class="halo-spectrum" /><span class="halo-amber" /><span class="halo-green" /><span class="halo-red" />
          </div>
          <form class="composer" @submit.prevent="submit">
            <button v-if="!capture" type="button" class="composer-mode" aria-label="打开指令面板"
              aria-haspopup="dialog" aria-keyshortcuts="Meta+k Control+k" :disabled="needsDock"
              :title="'打开指令面板 · ' + shortcutLabel" @click="openPalette">
              <FontAwesomeIcon v-if="control.directMode" :icon="faTerminal" />
              <ControlIcon v-else name="waveform" />
            </button>
            <MicrophoneWaveform v-if="capture" :analyser="capture.analyser" />
            <Textarea v-else ref="textarea" v-model="input" :readonly="dictating" :aria-label="control.directMode ? '命令输入' : '自然语言指令'"
              :placeholder="control.directMode ? '输入 TUI 命令' : '询问 Sage 或输入指令'"
              :maxlength="inputLimit" rows="1" class="command-input" @keydown="keydown" />
            <button v-if="!input && !capture && !needsDock" type="button" class="shortcut" aria-haspopup="dialog"
              aria-label="搜索快捷指令" title="搜索快捷指令 · 按 / 直接输入" @click="openPalette">{{ shortcutLabel }}</button>
            <Button v-if="control.inputReady && !capture" type="button" variant="ghost" size="icon" class="composer-voice-button"
              :disabled="liveActive || dictationPhase === 'stopping'" :aria-pressed="dictating"
              :aria-label="dictationLabel" :title="dictationLabel" @click="toggle(textarea?.$el)">
              <FontAwesomeIcon v-if="dictating" :icon="faStop" /><ControlIcon v-else name="microphone" />
            </Button>
            <Button v-if="control.busy" type="button" size="icon" class="send-button" aria-label="停止后续步骤" title="停止等待与后续步骤，已受理操作以 RC 回执为准" @click="control.cancel">
              <FontAwesomeIcon :icon="faStop" />
            </Button>
            <Button v-else-if="!capture" type="submit" size="icon" class="send-button" aria-label="发送指令" :disabled="dictating || !input.trim() || !control.connected || !control.inputReady">
              <ControlIcon name="send" />
            </Button>
          </form>
        </div>
        <LiveVoice v-if="control.liveReady" :disabled="dictating" @active="liveActive = $event" @capture="capture = $event" />
      </div>
      <p v-if="notice" class="config-note" aria-live="polite">{{ notice }}</p>
      <div v-if="!capture && (immersive || dictating || !control.inputReady || input.length)" class="composer-hint">
        <span v-if="dictating" aria-live="polite">{{ dictationPhase === 'starting' ? '正在请求麦克风…' : '听写结束后可编辑并发送' }}</span>
        <span v-else-if="!control.inputReady" :title="control.configError">AI 未配置</span>
        <template v-else>
          <span v-if="control.directMode" class="direct-note">直接命令 · 每行一条</span>
          <span class="typing-hint"><kbd>Enter</kbd> 发送　<kbd>Shift + Enter</kbd> 换行</span>
          <template v-if="input && !control.busy && !control.showRecovery">
            <span class="input-count">{{ input.length }} / {{ inputLimit }}</span>
            <button class="clear-draft" aria-label="清空草稿" @click="clearDraft">清空</button>
          </template>
        </template>
        <button v-if="immersive && !needsDock" class="collapse-dock" @click="hideDock">收起</button>
      </div>
      <p v-if="control.configError" class="config-note">{{ control.configError }}</p>
      <p v-if="control.logError" class="config-note log-error" aria-live="polite">{{ control.logError }}</p>
    </div>
  </footer>
</template>
