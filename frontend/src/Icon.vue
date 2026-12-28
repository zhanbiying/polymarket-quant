<script setup>
defineProps({ name: String });
const paths = {
  运行总览: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  套利扫描: "M3 9V4h5 M16 4h5v5 M21 15v5h-5 M8 20H3v-5 M2 12h20",
  概率模型: "M3 20V4 M3 20h18 M6 14l5-6 4 3 6-8 M16 3h5v5",
  钱包追踪: "M20 9V6H5a2 2 0 0 1 0-4h12v4 M3 4v15q0 2 2 2h15v-5 M21 11h-6v5h6z",
  模拟账本: "M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3",
  极速模拟: "M13 2L4 14h7l-1 8 10-13h-8z",
  refresh: "M20 11a8 8 0 1 0-1 5 M20 5v6h-6",
  pause: "M8 5v14 M16 5v14",
  resume: "M6 4l14 8-14 8z",
  arrow: "M4 12h16 M14 6l6 6-6 6",
  external: "M8 16L20 4 M9 4h11v11 M5 6H3v15h15v-3",
};
</script>
<template>
  <svg
    viewBox="0 0 24 24"
    width="17"
    height="17"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="paths[name]" />
  </svg>
</template>
