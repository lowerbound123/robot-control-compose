<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import { faMicrophone } from '@fortawesome/free-solid-svg-icons'

const props = defineProps<{ analyser: AnalyserNode | null }>()
const canvas = ref<HTMLCanvasElement>()
const unavailable = ref(false)
let frame = 0

onMounted(() => {
  const surface = canvas.value
  const analyser = props.analyser
  const draw = surface?.getContext('2d')
  if (!surface || !draw || !analyser) { unavailable.value = true; return }

  const samples = new Float32Array(analyser.fftSize)
  const levels = new Float32Array(120)
  const motion = matchMedia('(prefers-reduced-motion: reduce)')
  const style = getComputedStyle(surface)
  let lastBucket = -1
  let lastPaint = -Infinity
  const render = (time: number) => {
    frame = requestAnimationFrame(render)
    const bucket = Math.floor(time / 32)
    if (bucket === lastBucket) return
    const elapsed = Math.min(levels.length, bucket - lastBucket)
    lastBucket = bucket
    levels.copyWithin(0, elapsed)
    levels.fill(0, levels.length - elapsed)
    analyser.getFloatTimeDomainData(samples)
    let energy = 0
    for (const value of samples) energy += value * value
    // Scale the RMS level in dB so quiet speech is visible and silence stays flat.
    const db = 10 * Math.log10(energy / samples.length)
    levels[levels.length - 1] = Math.max(0, Math.min(1, (db + 54) / 54))

    if (motion.matches && time - lastPaint < 150) return
    lastPaint = time
    const width = surface.clientWidth, height = surface.clientHeight
    if (!width || !height) return
    const ratio = window.devicePixelRatio || 1
    const pixels = Math.round(width * ratio), rows = Math.round(height * ratio)
    if (surface.width !== pixels || surface.height !== rows) {
      surface.width = pixels
      surface.height = rows
    }
    draw.setTransform(pixels / width, 0, 0, rows / height, 0, 0)
    draw.clearRect(0, 0, width, height)
    const mid = height / 2, step = width / levels.length
    draw.fillStyle = style.color
    draw.globalAlpha = .28
    draw.fillRect(0, mid - .5, width, 1)
    draw.globalAlpha = 1
    draw.strokeStyle = style.color
    draw.lineWidth = Math.min(3, step * .6)
    draw.lineCap = 'round'
    draw.beginPath()
    levels.forEach((level, index) => {
      if (!level) return
      const x = (index + .5) * step, amplitude = (mid - 3) * level
      draw.moveTo(x, mid - amplitude)
      draw.lineTo(x, mid + amplitude)
    })
    draw.stroke()
  }
  frame = requestAnimationFrame(render)
})
onBeforeUnmount(() => cancelAnimationFrame(frame))
</script>

<template>
  <div class="microphone-waveform" role="img" aria-label="麦克风实时输入波形">
    <FontAwesomeIcon :icon="faMicrophone" aria-hidden="true" />
    <span v-if="unavailable">麦克风已开启，波形不可用</span>
    <canvas v-else ref="canvas" aria-hidden="true" />
  </div>
</template>

<style scoped>
.microphone-waveform {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 12px;
  min-width: 0;
  height: 38px;
  padding: 0 9px;
  color: var(--plot-line);
}
.microphone-waveform canvas { flex: 1; width: 0; min-width: 0; height: 36px; }
.microphone-waveform span { font-size: 13px; }
</style>
