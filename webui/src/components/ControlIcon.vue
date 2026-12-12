<script setup lang="ts">
// Shared 24-point symbols for the toolbar and camera controls.
const paths = {
  download: 'M12 3v12m-5-5 5 5 5-5M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4',
  history: 'M3.2 10A9 9 0 1 1 5 17.65M3 5v5h5m4-3v5l3 2',
  moon: 'M20.8 14.1A9 9 0 0 1 9.9 3.2a9 9 0 1 0 10.9 10.9Z',
  sun: 'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 1.5v2M12 20.5v2M1.5 12h2M20.5 12h2M4.6 4.6 6 6m12 12 1.4 1.4m0-14.8L18 6M6 18l-1.4 1.4',
  reset: 'M4 10a8.25 8.25 0 1 1 1.45 7M4 4.5V10h5.5',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM11 11h1v5m-1 0h2m-1-8.5v.2',
  camera: 'M3 8a2 2 0 0 1 2-2h2.6l1.1-2h6.6l1.1 2H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM16 12.5a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  fullscreen: 'M3 9V5a2 2 0 0 1 2-2h4m6 0h4a2 2 0 0 1 2 2v4m0 6v4a2 2 0 0 1-2 2h-4m-6 0H5a2 2 0 0 1-2-2v-4',
  contract: 'M3 9h4a2 2 0 0 0 2-2V3m6 0v4a2 2 0 0 0 2 2h4m0 6h-4a2 2 0 0 0-2 2v4m-6 0v-4a2 2 0 0 0-2-2H3',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  more: 'M5 12h.1M12 12h.1M19 12h.1',
  enter: 'M20 5v7a3 3 0 0 1-3 3H4m5-5-5 5 5 5',
  layers: 'm3 8 9-5 9 5-9 5-9-5Zm0 5 9 5 9-5M3 17l9 5 9-5',
  record: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  target: 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM12 2v5m0 10v5M2 12h5m10 0h5',
  expand: 'M14 4h6v6M20 4l-6.4 6.4M10 20H4v-6m0 6 6.4-6.4',
  pin: 'm15 3 6 6-2.4.6-4.3 4.3-.2 4.2-8.2-8.2 4.2-.2 4.3-4.3L15 3ZM10 14l-7 7',
  guides: 'M8.5 3v18m7-18v18M3 8.5h18m-18 7h18',
  equal: 'M2 6.5a1 1 0 0 1 1-1h18a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM8.7 6v12m6.6-12v12',
  focus: 'M2 8.5h3v7H2zm17 0h3v7h-3zM8 5.5h8v13H8z',
  microphone: 'M8.7 6a3.3 3.3 0 1 1 6.6 0v5a3.3 3.3 0 1 1-6.6 0ZM5.5 11a6.5 6.5 0 0 0 13 0M12 17.5v4m-3 0h6',
  send: 'M12 20V4M5 11l7-7 7 7',
  waveform: 'M2 11v2m4-6v10m4-14v18m4-15v12m4-9v6m4-4v2',
}
defineProps<{ name: keyof typeof paths }>()
</script>

<template>
  <svg class="control-icon" viewBox="0 0 24 24" width="20" height="20" stroke="currentColor"
    fill="none" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path :d="paths[name]" />
  </svg>
</template>
