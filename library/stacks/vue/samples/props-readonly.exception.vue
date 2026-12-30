<script setup lang="ts">
import { ref } from 'vue';
const props = defineProps<{ label: string }>();
const emit = defineEmits<{ save: [label: string] }>();
// Bản nháp riêng của component: sửa thoải mái, cha chỉ nhận khi người dùng lưu.
const draft = ref(props.label);
function reset() {
  draft.value = props.label;
}
</script>
<template>
  <section>
    <input v-model="draft" aria-label="Nhãn" />
    <button type="button" @click="reset">Hủy</button>
    <button type="button" @click="emit('save', draft)">Lưu</button>
  </section>
</template>
