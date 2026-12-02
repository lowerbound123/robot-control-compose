<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { FontAwesomeIcon } from '@fortawesome/vue-fontawesome'
import { faClockRotateLeft, faXmark } from '@fortawesome/free-solid-svg-icons'
import { activityLabels, activityTitles, isActive } from '@/lib/agent-activity'
import { useControlStore } from '@/stores/control'

const control = useControlStore()
const open = ref(false)
const trigger = ref<HTMLButtonElement>()
const active = computed(() => control.activities.filter(isActive).length)
const time = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
function close() { open.value = false; trigger.value?.focus() }
function escape(event: KeyboardEvent) { if (event.key === 'Escape' && open.value) close() }
onMounted(() => window.addEventListener('keydown', escape))
onBeforeUnmount(() => window.removeEventListener('keydown', escape))
</script>

<template>
  <aside class="agent-history">
    <button ref="trigger" type="button" class="history-trigger" aria-label="History · Agent 操作历史"
      aria-controls="agent-history-panel" :aria-expanded="open" @click="open = !open">
      <FontAwesomeIcon :icon="faClockRotateLeft" /><span>History</span>
      <span v-if="active" class="active-count" :aria-label="`${active} 项进行中`">{{ active }}</span>
    </button>
    <section v-show="open" id="agent-history-panel" class="history-panel" aria-label="Agent 操作历史">
      <header><h2>操作历史</h2><button type="button" aria-label="关闭操作历史" @click="close"><FontAwesomeIcon :icon="faXmark" /></button></header>
      <p v-if="!control.activities.length" class="empty">本页还没有 Agent 操作</p>
      <ol v-else>
        <li v-for="row in control.activities" :key="row.id">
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

<style scoped>
.agent-history { position: fixed; left: max(20px, env(safe-area-inset-left)); bottom: max(20px, env(safe-area-inset-bottom)); z-index: 8; }
.history-trigger { position: relative; display: grid; place-content: center; justify-items: center; gap: 3px; width: 64px; height: 64px; border-radius: 50%; border: 1px solid var(--glass-edge); box-shadow: var(--glass-shadow); background: var(--surface-solid, var(--background)); color: var(--foreground); cursor: pointer; font-size: 11px; font-weight: 600; }
.history-trigger svg { font-size: 19px; }
.history-trigger[aria-expanded=true], .history-trigger:hover { background: var(--surface-hover, var(--secondary)); }
.active-count { position: absolute; top: -2px; right: -2px; min-width: 21px; padding: 2px 5px; border-radius: 20px; background: var(--primary); color: var(--primary-foreground); font-variant-numeric: tabular-nums; }
.history-panel { position: absolute; bottom: calc(100% + 10px); left: 0; width: min(370px, calc(100vw - 32px)); max-height: min(60dvh, 480px); display: flex; flex-direction: column; background: var(--surface-solid, var(--background)); color: var(--foreground); border: 1px solid var(--surface-border, var(--border)); box-shadow: var(--glass-shadow); border-radius: 18px; overflow: hidden; }
.history-panel header, .history-action, .history-meta { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.history-panel header { padding: 10px 14px 10px 18px; border-bottom: 1px solid var(--surface-border, var(--border)); }
.history-panel h2 { margin: 0; font-size: 15px; font-weight: 600; }
.history-panel header button { padding: 6px 10px; cursor: pointer; }
.history-panel ol { overflow: auto; overscroll-behavior: contain; list-style: none; margin: 0; padding: 0 18px; }
.history-panel li { padding: 11px 0; overflow-wrap: anywhere; }
.history-panel li + li { border-top: 1px solid var(--surface-border, var(--border)); }
.history-meta, .history-panel code { font-size: 11px; color: var(--text-dim, #637286); }
.history-action { margin: 3px 0; font-size: 14px; }
.history-panel p { font-size: 12px; color: var(--text-secondary, #47566a); margin: 2px 0; }
.history-panel .empty { padding: 24px 18px; }
.state { flex: none; font-size: 12px; color: var(--muted-foreground); }
.state:is([data-state=starting],[data-state=queued],[data-state=running],[data-state=unknown]) { color: var(--warning-text, #895b14); }
.state[data-state=succeeded] { color: var(--success-text, #27755a); }
.state[data-state=failed] { color: var(--error-text, #ad453b); }
@media (max-width: 1020px) {
  .agent-history { left: max(12px, env(safe-area-inset-left)); bottom: max(8px, env(safe-area-inset-bottom)); }
  .history-trigger { width: 52px; height: 52px; gap: 1px; }
  :global(.app-shell .composer-area) { padding-bottom: max(66px, calc(env(safe-area-inset-bottom) + 60px)); }
}
</style>
