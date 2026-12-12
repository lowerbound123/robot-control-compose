<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import ControlIcon from './ControlIcon.vue'
import { faXmark } from '@fortawesome/free-solid-svg-icons'
import { activityLabels, activityTitles, isActive } from '@/lib/agent-activity'
import { useControlStore } from '@/stores/control'

const control = useControlStore()
const open = ref(false)
const trigger = ref<HTMLButtonElement>()
const active = computed(() => control.activities.filter(isActive).length)
const time = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
function close() { open.value = false; trigger.value?.focus() }
const root = ref<HTMLElement>()
const query = ref('')
const filter = ref('all')
const filters = [['all', '全部'], ['active', '进行中'], ['issues', '需关注']]
const filtered = computed(() => {
  const term = query.value.trim().toLowerCase()
  return control.activities.filter(row => {
    if (filter.value === 'active' && !isActive(row)) return false
    if (filter.value === 'issues' && !['unknown', 'failed', 'terminated', 'cancelled'].includes(row.state)) return false
    return !term || [row.source, row.tool, row.target, row.operationId, row.detail, activityTitles[row.tool],
      activityLabels[row.state]].some(value => value?.toLowerCase().includes(term))
  })
})
function dismiss(event: Event) {
  if (open.value && !root.value?.contains(event.target as Node)) open.value = false
}
onMounted(() => {
  document.addEventListener('pointerdown', dismiss)
  document.addEventListener('focusin', dismiss)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', dismiss)
  document.removeEventListener('focusin', dismiss)
})
</script>

<template>
  <aside ref="root" class="agent-history" @keydown.esc.prevent="close">
    <button ref="trigger" type="button" class="history-trigger icon-action" title="操作历史" aria-label="History · Agent 操作历史"
      aria-controls="agent-history-panel" :aria-expanded="open" @click="open = !open">
      <ControlIcon name="history" />
      <span v-if="active" class="active-count" :aria-label="`${active} 项进行中`">{{ active }}</span>
    </button>
    <section v-show="open" id="agent-history-panel" class="history-panel panel" aria-label="Agent 操作历史">
      <header class="panel-heading"><h2>操作历史</h2><button class="icon-action" type="button" aria-label="关闭操作历史" @click="close"><FontAwesomeIcon :icon="faXmark" /></button></header>
      <div v-if="control.activities.length" class="history-filters">
        <input v-model="query" type="search" aria-label="搜索操作历史" placeholder="搜索工具、实例或回执 ID" />
        <div class="segmented" role="group" aria-label="筛选操作">
          <button v-for="[key, label] in filters" :key="key" :aria-pressed="filter === key" @click="filter = key">{{ label }}</button>
        </div>
      </div>
      <p v-if="!control.activities.length" class="empty">本页还没有 Agent 操作</p>
      <p v-else-if="!filtered.length" class="empty">没有符合条件的操作</p>
      <ol v-else>
        <li v-for="row in filtered" :key="row.id">
          <div class="history-meta"><span>{{ row.source }} · #{{ row.id }} <template v-if="activityTitles[row.tool]">· {{ row.tool }}</template></span><time :datetime="new Date(row.startedAt).toISOString()">{{ time.format(row.startedAt) }}</time></div>
          <div class="history-action"><strong>{{ activityTitles[row.tool] ?? row.tool }}</strong><span class="state" :data-state="row.state">{{ activityLabels[row.state] }}</span></div>
          <p v-if="row.target">{{ row.target }}</p>
          <code v-if="row.operationId" :title="row.operationId">{{ row.operationId }}</code>
          <p v-if="row.detail">{{ row.detail }}</p>
        </li>
      </ol>
    </section>
  </aside>
</template>
