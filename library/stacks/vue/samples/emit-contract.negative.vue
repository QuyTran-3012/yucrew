// library-expected: TS2345
<script setup lang="ts">
const props = defineProps<{ label: string }>();
const emit = defineEmits<{ save: [label: string] }>();
function submit() {
  emit('confirm', props.label);
}
</script>
<template>
  <section>
    <span>{{ props.label }}</span>
    <button type="button" @click="submit">Submit</button>
  </section>
</template>
