<script setup lang="ts">
const props = defineProps<{ label: string; print: () => void }>();
function submit() {
  props.print();
}
</script>
<template>
  <section>
    <span>{{ props.label }}</span>
    <button type="button" @click="submit">Submit</button>
  </section>
</template>
