JSX trong TypeScript phải dùng `.tsx` ([nguồn](https://react.dev/learn/typescript)). React không bắt buộc cây thư mục. Các cây và chiều import là quy ước thư viện, nhường quy ước project.

Project nhỏ:
```text
src/
  main.tsx              # Tạo root
  app.tsx               # Ghép màn và provider
  catalog-view.tsx      # Component
  use-catalog.ts        # Hook
  theme-context.tsx     # Context
  catalog-api.ts        # Gọi API
  catalog-view.test.tsx # Test cạnh file
```
Project lớn:
```text
src/
  app/                  # Ghép app, provider
  features/catalog/
    index.ts            # API công khai
    ui/                 # Component
    model/              # Hook, context, kiểu riêng
    data/               # Gọi API
    tests/              # Test tích hợp
  shared/               # Dùng chung
```
Dùng tên file kebab-case; hook bắt đầu bằng `use-`. Test đơn vị cạnh file, ví dụ `ui/catalog-view.test.tsx`. App import API feature và shared. Feature chỉ import shared hoặc `index.ts` công khai feature khác, không import nội bộ feature khác. Shared không import app hay feature; model không import ui hay data; data không import ui.

Giữ cùng file khi chỉ dùng trong một màn và cùng thay đổi. Tách khi được dùng ở nơi khác hoặc cần test riêng; hook cần mục đích, đầu vào và đầu ra rõ ([nguồn](https://react.dev/learn/reusing-logic-with-custom-hooks)).
