<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import { faSliders } from '@fortawesome/free-solid-svg-icons'
import presets from '../../live-presets.mjs'
import { geminiPost } from '@/lib/gemini-delegate'
import type { LiveProvider } from '@/lib/translator'

const props = defineProps<{ providers: readonly LiveProvider[]; disabled: boolean }>()
const emit = defineEmits<{ select: [provider: LiveProvider, voice: string] }>()
const names = { openai: 'GPT-Live', gemini: 'Gemini 4 Live' }
function read(key: string) { try { return localStorage.getItem('sage.live.' + key) || '' } catch { return '' } }
function save(key: string, value: string) { try { localStorage.setItem('sage.live.' + key, value) } catch { /* Preferences still apply to this page. */ } }
const savedProvider = read('provider') as LiveProvider
const provider = ref(props.providers.includes(savedProvider) ? savedProvider : props.providers[0])
const savedGemini = read('gemini')
const voices = ref({ openai: presets.openai.includes(read('openai')) ? read('openai') : 'marin', gemini: savedGemini || 'Kore' })
const catalog = ref<string[]>(presets.gemini)
const query = ref(''), notice = ref(''), expanded = ref(false)
const root = ref<HTMLElement>(), trigger = ref<HTMLButtonElement>()
const choices = computed(() => {
  const selected = voices.value[provider.value]
  const all = provider.value === 'openai' ? presets.openai : catalog.value
  return [...new Set([selected, ...all.filter(name => name.toLowerCase().includes(query.value.trim().toLowerCase()))])]
})
let loaded = false
let loading: AbortController | undefined
async function loadCatalog() {
  if (loading || loaded) return
  const controller = loading = new AbortController()
  const result = new Set(presets.gemini)
  const pages = new Set<string>()
  let page = ''
  notice.value = '正在加载音色…'
  try {
    do {
      if (pages.has(page)) throw Error('repeated page')
      pages.add(page)
      const reply = await geminiPost('voices', { page }, controller.signal)
      if (!Array.isArray(reply.voices) || typeof reply.next !== 'string') throw Error('invalid catalog')
      for (const voice of reply.voices) if (typeof voice === 'string' && voice) result.add(voice)
      page = reply.next
    } while (page)
    catalog.value = [...result].sort()
    if (!result.has(voices.value.gemini)) voices.value.gemini = 'Kore'
    loaded = true
    notice.value = ''
  } catch { if (!controller.signal.aborted) notice.value = '扩展音色加载失败，可使用内置预设。' }
  finally { loading = undefined }
}
watch(() => props.providers, allowed => { if (!allowed.includes(provider.value)) provider.value = allowed[0] })
watch(() => props.disabled, value => { if (value) expanded.value = false })
watch(provider, value => { query.value = ''; save('provider', value) })
watch([provider, () => voices.value[provider.value]], ([service, voice]) => {
  save(service, voice)
  emit('select', service, voice)
}, { immediate: true, flush: 'sync' })
watch([expanded, provider], ([open, service]) => { if (open && service === 'gemini') void loadCatalog() })
function dismiss(event: PointerEvent) { if (!root.value?.contains(event.target as Node)) expanded.value = false }
function escape() { expanded.value = false; trigger.value?.focus() }
onMounted(() => document.addEventListener('pointerdown', dismiss))
onBeforeUnmount(() => { document.removeEventListener('pointerdown', dismiss); loading?.abort() })
</script>
<template>
  <div ref="root" class="live-preferences" @keydown.esc.stop="escape">
    <button ref="trigger" type="button" class="voice-settings-button" :disabled="disabled" aria-label="通话设置"
      :title="'通话设置 · ' + names[provider] + ' · ' + voices[provider]" :aria-expanded="expanded" @click="expanded = !expanded">
      <FontAwesomeIcon :icon="faSliders" />
    </button>
    <section v-if="expanded" class="voice-settings-panel" aria-label="通话设置">
      <label>通话模型<select v-model="provider"><option v-for="id in providers" :key="id" :value="id">{{ names[id] }}</option></select></label>
      <label v-if="provider === 'gemini'">搜索音色<input v-model="query" type="search" placeholder="输入音色名称" /></label>
      <label>预设音色<select v-model="voices[provider]"><option v-for="name in choices" :key="name">{{ name }}</option></select></label>
      <small v-if="notice && provider === 'gemini'" role="status">{{ notice }}</small>
    </section>
  </div>
</template>
