<script setup lang="ts">
defineProps<{ tags: string[] }>()
</script>

<template>
  <span v-if="tags.length" class="tag-list">
    <span v-for="tag in tags" :key="tag">{{ tag }}</span>
  </span>
</template>
