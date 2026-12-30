# Tổ chức NestJS

Nest yêu cầu provider dùng ngoài module được module sở hữu export và consumer import module sở hữu ([modules](https://docs.nestjs.com/modules)). 

Quy ước thư viện nhường quy ước project: trong `src/items/`, đặt `items.module.ts`, `items.controller.ts`, `items.service.ts`; file kebab-case. DTO: `items/dto/create-item.dto.ts`; guard, interceptor, filter ở `items/` với hậu tố `.guard.ts`, `.interceptor.ts`, `.filter.ts`. Dùng chung: `src/common/`.

Khi cần thay adapter, đặt interface và token tại `items/item-store.port.ts`; adapter tại `items/item-store.adapter.ts`. Module nối token với adapter. Controller gọi service; service dùng port; adapter không import controller. Feature khác import `ItemsModule` và provider được export; không import file nội bộ. Kiểu hoặc token chia sẻ đặt ở API công khai.

Đặt `items.service.spec.ts` cạnh service và test tích hợp module ở `test/`; theo quy ước project. Tách file khi khác trách nhiệm; tách module khi có API. Giữ service nhỏ trong một file, không tạo port hay module cho mỗi method.

Trước `forwardRef`, chuyển token khỏi vòng import file, hoặc tách phần chung/điều phối để phụ thuộc một chiều. Nếu vòng module hoặc provider không tách được, dùng `forwardRef` hai phía và test module ([circular dependency](https://docs.nestjs.com/fundamentals/circular-dependency)).
