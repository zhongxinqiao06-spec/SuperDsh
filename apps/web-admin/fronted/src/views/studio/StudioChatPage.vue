<script setup lang="ts">
import { useRoute } from 'vue-router'
import StudioChatWorkspace from './components/StudioChatWorkspace.vue'

const route = useRoute()
</script>
<template>
  <StudioChatWorkspace
    :key="route.path"
    :thread="String(route.params.thread ?? '')"
    :work-id="String(route.params.id ?? '')"
  />
</template>
