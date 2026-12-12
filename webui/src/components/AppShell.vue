<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { FontAwesomeIcon as Icon } from '@fortawesome/vue-fontawesome'
import { faPause, faPlay, faChevronDown } from '@fortawesome/free-solid-svg-icons'
import ControlIcon from './ControlIcon.vue'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import AgentHistory from './AgentHistory.vue'
import CommandComposer from './CommandComposer.vue'
import RuntimeOverview from './RuntimeOverview.vue'
import { useControlStore } from '@/stores/control'
import { useCameraStore } from '@/stores/camera'
import { usePoseStore } from '@/stores/pose'
import { useThemeStore } from '@/stores/theme'
const route = useRoute()
const control = useControlStore()
const camera = useCameraStore()
const pose = usePoseStore()
const theme = useThemeStore()
const workspace = ref<HTMLElement>()
const composer = ref<InstanceType<typeof CommandComposer>>()
const assistantButton = ref<HTMLButtonElement>()
const immersive = ref(false)
const modeButton = ref<HTMLButtonElement>()
const overview = ref<InstanceType<typeof RuntimeOverview>>()
const themeAction = computed(() => theme.current === 'dark' ? '切换到浅色主题' : '切换到深色主题')
const current = computed(() => String(route.meta.section || 'monitor'))
const pages = [
  { key: 'monitor', title: '监控' },
  { key: 'joints', title: '关节位姿' },
  { key: 'eef', title: '末端位姿' },
]
function toggleImmersive() {
  immersive.value = !immersive.value
  workspace.value?.scrollTo(0, 0)
  nextTick(() => modeButton.value?.focus({ preventScroll: true }))
}
function monitorKey(event: KeyboardEvent) {
  if (current.value !== 'monitor' || event.defaultPrevented || event.isComposing
    || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey || event.repeat
    || document.querySelector('dialog[open]') || (event.target as Element)?.closest?.('input:focus,textarea:focus,select:focus,[contenteditable]')) return
  if (event.key.toLowerCase() === 'f' || (event.key === 'Escape' && immersive.value)) {
    event.preventDefault()
    toggleImmersive()
  }
}
watch(() => route.path, () => {
  if (current.value !== 'monitor') immersive.value = false
  workspace.value?.scrollTo(0, 0)
})
watch(() => (control.status?.connector as { generation?: number } | undefined)?.generation, () => pose.clearReference())
onMounted(() => {
  document.addEventListener('keydown', monitorKey)
  theme.start(); void control.start(); camera.start(); pose.start()
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', monitorKey)
  theme.stop(); camera.dispose(); pose.dispose(); control.stop()
})
</script>

<template>
  <Tabs :model-value="current" class="app-shell" :class="{ 'is-immersive': immersive }">
    <header class="topbar">
      <div class="identity">
        <RouterLink class="app-name" to="/monitor" aria-label="Robot Control 监控首页">
          <svg viewBox="0 0 32 32" width="31" height="31" fill="none" aria-hidden="true"
            stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3.5 27.5H18m-11-4 3.6-8.9m3.6 8.9-1.5-7.7M15 9.5l6.1-4a3.5 3.5 0 0 1 4.2 5.6l-7.8 4.2"/>
            <circle cx="12" cy="11" r="4.5"/>
            <path d="m24 12 1.2 3.8m-3.9 3.3 1.2-2.7 5-1.2 2.2 2.2M23 8h.1"/>
          </svg>
          <span>Robot Control</span>
        </RouterLink>
        <button class="connection" :data-connected="control.connected" aria-haspopup="dialog"
          :title="control.connectionError || '查看运行详情'" @click="overview?.show()">
          <span class="status-dot" />{{ control.connected ? '已连接' : '未连接' }}<Icon :icon="faChevronDown" />
        </button>
      </div>
      <nav class="top-navigation" aria-label="页面导航">
        <TabsList class="nav-tabs">
          <TabsTrigger v-for="page in pages" :key="page.key" :value="page.key" as-child class="nav-tab">
            <RouterLink :to="'/' + page.key">{{ page.title }}</RouterLink>
          </TabsTrigger>
        </TabsList>
      </nav>
      <div class="top-actions">
        <Button size="sm" class="run-button" :class="{ running: control.policyRunning }" :disabled="!control.canTogglePause"
          :title="control.policyRunning ? '暂停当前策略运行' : '恢复策略运行'" @click="control.togglePause">
          <Icon :icon="control.policyRunning ? faPause : faPlay" />{{ control.policyRunning ? '暂停' : '恢复' }}
        </Button>
        <button v-if="immersive" ref="assistantButton" class="icon-action assistant-trigger" aria-label="唤起指令面板" :disabled="composer?.needsDock"
          aria-haspopup="dialog" title="指令面板 · ⌘K / Ctrl+K" @click="composer?.openPalette()">
          <ControlIcon name="waveform" />
        </button>
        <Button variant="outline" size="sm" :disabled="!control.canReset" title="移动到配置的复位姿态，并保持暂停" @click="control.reset">
          <ControlIcon name="reset" />复位
        </Button>
        <span class="separator" />
        <Button variant="ghost" size="icon-sm" :disabled="!control.canExportLog" title="导出 AI 运行日志，未接管时会先接管并暂停策略" aria-label="导出 AI 运行日志" @click="control.exportLog">
          <ControlIcon name="download" />
        </Button>
        <AgentHistory />
        <Button variant="ghost" size="icon-sm" class="theme-toggle" :title="themeAction" :aria-label="themeAction" @click="theme.toggle">
          <ControlIcon :name="theme.current === 'dark' ? 'sun' : 'moon'" />
        </Button>
      </div>
    </header>
    <main ref="workspace" class="workspace">
      <div class="workspace-inner">
        <TabsContent :value="current" class="monitor-content">
          <RouterView v-slot="{ Component }">
            <component :is="Component" v-bind="current === 'monitor' ? { immersive } : {}">
              <template #monitorMode>
                <button ref="modeButton" class="tool-button immersive-toggle" :aria-pressed="immersive"
                  :aria-label="immersive ? '退出沉浸模式' : '进入沉浸模式'" aria-keyshortcuts="F"
                  :title="immersive ? '退出沉浸模式 · Esc' : '沉浸模式 · F'" @click="toggleImmersive">
                  <ControlIcon :name="immersive ? 'contract' : 'fullscreen'" />
                  <span>{{ immersive ? '退出沉浸' : '沉浸' }}</span>
                </button>
              </template>
              <RuntimeOverview ref="overview" :compact="current !== 'monitor' || (!!route.params.camera && !immersive)" />
            </component>
          </RouterView>
        </TabsContent>
      </div>
    </main>
    <CommandComposer ref="composer" :immersive="immersive" @hide="assistantButton?.focus()" />
  </Tabs>
</template>
