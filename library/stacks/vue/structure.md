# Tổ chức file Vue

Quy ước thư viện nhường quy ước sẵn có của project. Với `records`, đặt dưới `src/features/records/`:

- `record-list.vue`: component và state của màn hình.
- `use-records.ts`: composable khi logic có lifecycle hoặc được dùng lại.
- `record-api.ts`: gọi API và chuyển dữ liệu; `record-types.ts`: kiểu của feature.
- `record-store.ts`: chỉ tạo khi state được nhiều nhánh UI cùng dùng.
- `record-list.test.ts`, `use-records.test.ts`: test cạnh file tương ứng.
- `index.ts`: chỉ export component, hàm và kiểu mà feature khác cần.

App và feature khác chỉ nhập qua `features/records/index.ts`, không nhập file nội bộ. Component có thể gọi composable hoặc adapter; composable có thể gọi adapter; adapter dùng kiểu, không import component hay store. Shared không import feature.

Tách component khi có hợp đồng UI, state và test riêng; tách composable khi tái dùng hoặc quản lý lifecycle. Giữ phép tính nhỏ trong component, parser cạnh adapter.

Vue hỗ trợ SFC và composable, không bắt buộc cây trên: [SFC](https://vuejs.org/guide/scaling-up/sfc.html), [composable](https://vuejs.org/guide/reusability/composables.html). Với SSR, không đặt state người dùng hoặc request ở module level; tạo app và state riêng mỗi request ([SSR](https://vuejs.org/guide/scaling-up/ssr.html#cross-request-state-pollution)).
