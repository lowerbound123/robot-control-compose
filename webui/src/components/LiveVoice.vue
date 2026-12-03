<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import { faPhone, faPhoneSlash } from '@fortawesome/free-solid-svg-icons'
import { Button } from '@/components/ui/button'
import { LiveCall, type LivePhase } from '@/lib/live-call'
import LivePreferences from './LivePreferences.vue'
import { GeminiCall } from '@/lib/gemini-call'
import type { LiveProvider } from '@/lib/translator'
import { useControlStore } from '@/stores/control'

const props = defineProps<{ disabled?: boolean }>()
const control = useControlStore()
const emit = defineEmits<{ capture: [input: { analyser: AnalyserNode | null } | null]; active: [value: boolean] }>()
const audio = ref<HTMLAudioElement>()
const phase = ref<LivePhase>('ended')
const label = computed(() => ({ ended: '开始语音通话', connecting: '取消连接', connected: '结束通话', closing: '正在结束通话' })[phase.value])
const status = ref('')
let call: LiveCall | GeminiCall | undefined
let provider: LiveProvider = 'openai', voice = 'marin'
function select(service: LiveProvider, preset: string) { provider = service; voice = preset }
let context: AudioContext | undefined
let source: MediaStreamAudioSourceNode | undefined
let meteredTrack: MediaStreamTrack | undefined
function stopWaveform() {
  meteredTrack?.removeEventListener('ended', stopWaveform)
  meteredTrack = undefined
  emit('capture', null)
  source?.disconnect()
  source = undefined
  if (context) void context.close().catch(() => {})
  context = undefined
}
function showMicrophone(stream: MediaStream) {
  const track = stream.getAudioTracks()[0]
  if (!track || track.readyState === 'ended') return
  meteredTrack = track
  track.addEventListener('ended', stopWaveform, { once: true })
  let analyser: AnalyserNode | null = null
  if (context) {
    try {
      const node = context.createAnalyser()
      node.fftSize = 2048
      source = context.createMediaStreamSource(stream)
      source.connect(node)
      analyser = node
    } catch { /* Microphone capture can continue without metering. */ }
  }
  emit('capture', { analyser })
}
function toggle() {
  if (phase.value !== 'ended') { call?.close(); return }
  if (props.disabled || !audio.value) return
  // Resume during the click so metering also works in browsers with autoplay restrictions.
  try {
    context = new AudioContext(provider === 'gemini' ? { sampleRate: 16000 } : undefined)
    if (provider === 'openai') void context.resume().catch(() => {})
  } catch { /* WebRTC may still be available without Web Audio. */ }
  const update = (next: LivePhase, text: string) => {
    phase.value = next
    emit('active', next !== 'ended')
    status.value = text
    if (next === 'closing' || next === 'ended') stopWaveform()
  }
  if (provider === 'gemini' && !context) { update('ended', '浏览器无法启动 Gemini 通话所需的音频设备。'); return }
  const session = control.createLiveSession()
  call = provider === 'gemini'
    ? new GeminiCall(context!, voice, session, update, showMicrophone)
    : new LiveCall(audio.value, session, update, showMicrophone, voice)
  void call.start()
}
function dispose() { call?.dispose() }
window.addEventListener('pagehide', dispose)
onBeforeUnmount(() => { window.removeEventListener('pagehide', dispose); dispose() })
</script>
<template>
  <div class="live-controls">
    <LivePreferences :providers="control.liveProviders" :disabled="phase !== 'ended' || !!disabled" @select="select" />
    <Button type="button" variant="secondary" size="icon" class="composer-voice-button live-call-button"
      :aria-label="label" :title="label" :aria-pressed="phase !== 'ended'"
      :disabled="phase === 'closing' || (phase === 'ended' && disabled)" @click="toggle">
      <FontAwesomeIcon :icon="phase === 'ended' ? faPhone : faPhoneSlash" />
    </Button>
  </div>
  <span class="live-call-status" aria-live="polite">{{ status }}</span>
  <audio ref="audio" autoplay />
</template>
