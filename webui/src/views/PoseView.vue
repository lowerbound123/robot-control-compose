<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { FontAwesomeIcon as Icon } from '@fortawesome/vue-fontawesome'
import ControlIcon from '@/components/ControlIcon.vue'
import { faCrosshairs, faXmark } from '@fortawesome/free-solid-svg-icons'
import PoseChart from '@/components/PoseChart.vue'
import { usePoseStore } from '@/stores/pose'
import type { PoseMode } from '@/lib/pose/window'
import { feedbackCsv, type ArmFilter } from '@/lib/pose/comparison'
import { downloadBlob, fileTime } from '@/lib/download'

const route = useRoute()
const pose = usePoseStore()
const mode = computed(() => route.meta.section as PoseMode)
const title = computed(() => mode.value === 'joints' ? '关节位姿' : '末端位姿')
const arm = ref<ArmFilter>('both')
const arms = [{ id: 'left', label: '左臂', offset: 0 }, { id: 'right', label: '右臂', offset: 7 }] as const
const filters = [{ id: 'both', label: '双臂' }, ...arms] as const
const visible = computed(() => arms.filter(a => arm.value === 'both' || arm.value === a.id))
const stamp = new Intl.DateTimeFormat('zh-CN', { hour12: false, timeStyle: 'medium' })
const downloadError = ref('')
function download() {
  const sample = pose.sample()
  if (!sample) return
  downloadError.value = ''
  try {
    const csv = feedbackCsv(mode.value, arm.value, sample, pose.reference)
    downloadBlob(new Blob([csv], { type: 'text/csv;charset=utf-8' }),
      'robot-control-' + mode.value + '-' + arm.value + '-' + fileTime() + '.csv')
  } catch { downloadError.value = 'CSV 下载失败，请重试' }
}
</script>

<template>
  <section class="pose-page" :data-samples="pose.status.count" :data-connected="pose.status.connected" :aria-label="title">
    <div class="view-heading">
      <div class="view-title">
        <h1>{{ title }}</h1>
        <div class="segmented" role="group" aria-label="筛选手臂">
          <button v-for="item in filters" :key="item.id" :aria-pressed="arm === item.id" @click="arm = item.id">{{ item.label }}</button>
        </div>
      </div>
      <div class="view-tools">
        <button class="tool-button" :class="{ marked: pose.reference }" :disabled="!pose.reference && !pose.available"
          :title="pose.reference ? '清除两种位姿的参考值' : '记录双臂最新反馈，查看数值差异'" @click="pose.toggleReference">
          <Icon :icon="pose.reference ? faXmark : faCrosshairs" />{{ pose.reference ? '清除参考' : '设为参考' }}
        </button>
        <button class="tool-button" :disabled="!pose.available" title="下载当前所选手臂的最新反馈与参考值" @click="download">
          <ControlIcon name="download" />导出 CSV
        </button>
      </div>
    </div>
    <slot />
    <div class="pose-intro">
      <span v-if="pose.status.error" class="pose-error">{{ pose.status.error }}<template v-if="pose.status.values"> · 显示最后有效值</template></span>
      <span v-else class="feed-state"><i class="status-dot" :class="{ online: pose.available }" />{{ pose.available ? '实时反馈 · 60 秒' : '等待机器人反馈' }}</span>
      <span v-if="pose.reference" class="reference-note">参考 {{ stamp.format(pose.reference.time) }} · Δ 为当前值减参考值</span>
      <span v-else>滚轮或方向键回看 · 读数始终显示最新反馈</span>
    </div>
    <p v-if="downloadError" class="pose-error" role="alert">{{ downloadError }}</p>
    <section v-for="item in visible" :key="mode + item.id" class="pose-arm" :aria-label="item.label">
      <h2>{{ item.label }}</h2>
      <div class="pose-grid">
        <PoseChart v-for="channel in 7" :key="channel" :mode="mode" :channel="item.offset + channel - 1" />
      </div>
    </section>
  </section>
</template>
