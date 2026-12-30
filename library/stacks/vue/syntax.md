Đã kiểm: Vue 3.5.22, vue-tsc 3.1.0, TypeScript 5.9.3.

### Đưa prop đã tách vào composable
Từ: 3.5. Nguồn: [1]
```vue good
<script setup lang="ts">
import {computed,toValue} from 'vue'
const {id=''}=defineProps<{id?:string}>()
const use=(x:()=>string)=>computed(()=>toValue(x))
const out=use(()=>id)
</script><template>{{out}}</template>
```
```vue old
<script setup lang="ts">
import {computed} from 'vue'
const {id=''}=defineProps<{id?:string}>()
const use=(x:string)=>computed(()=>x)
const out=use(id)
</script><template>{{out}}</template>
```
Công cụ báo: không, vì `id` là giá trị lúc gọi; prop đổi mà `out` giữ giá trị cũ.
### Mặc định của model đặt ở cha
Từ: 3.4. Nguồn: [2]
```vue good
<script setup lang="ts">
const m=defineModel<string>({required:true})
</script><template><input v-model="m"></template>
```
```vue old
<script setup lang="ts">
const m=defineModel<string>({default:'x'})
</script><template><input v-model="m"></template>
```
Công cụ báo: không, vì con hiện `x` còn ref của cha vẫn undefined.
### Theo dõi mảng bị push
Từ: 3.5. Nguồn: [3]
```ts good
import {watch,type Ref} from 'vue'
export const on=(a:Ref<number[]>,f:()=>void)=>watch(a,f,{deep:1})
```
```ts old
import {watch,type Ref} from 'vue'
export const on=(a:Ref<number[]>,f:()=>void)=>watch(a,f)
```
Công cụ báo: không, vì chỉ gán mảng mới gọi `f`, `push` thì không.
### Đọc phụ thuộc trước await
Từ: 3.0. Nguồn: [3]
```ts good
import {watchEffect,type Ref} from 'vue'
export const run=(id:Ref<string>,f:(s:string)=>void)=>watchEffect(async()=>{const v=id.value;await 0;f(v)})
```
```ts old
import {watchEffect,type Ref} from 'vue'
export const run=(id:Ref<string>,f:(s:string)=>void)=>watchEffect(async()=>{await 0;f(id.value)})
```
Công cụ báo: không, vì đọc sau await không được theo dõi; `id` đổi mà `f` không chạy lại.
### Đăng ký cleanup trước await
Từ: 3.5. Nguồn: [3]
```ts good
import {onWatcherCleanup,watch,type Ref} from 'vue'
export const run=(id:Ref<string>,stop:()=>void)=>watch(id,async()=>{onWatcherCleanup(stop);await 0})
```
```ts old
import {onWatcherCleanup,watch,type Ref} from 'vue'
export const run=(id:Ref<string>,stop:()=>void)=>watch(id,async()=>{await 0;onWatcherCleanup(stop)})
```
Công cụ báo: không, vì sau await không còn watcher hiện hành nên `stop` không được gọi; hook như `onUnmounted` trong composable async cũng vậy.
## Nguồn
[1]: https://vuejs.org/guide/components/props.html#reactive-props-destructure
[2]: https://vuejs.org/guide/components/v-model.html
[3]: https://vuejs.org/guide/essentials/watchers.html
