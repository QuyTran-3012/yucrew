# Skill đi kèm AegisFlow

Các skill mà `config/skills.yaml` gán cho stage. App tự đọc thư mục này, không cần đặt `YUCREW_SKILL_ROOTS`.

| Skill | Nguồn | Commit | Giấy phép |
| --- | --- | --- | --- |
| `api-design-principles` | https://github.com/wshobson/agents · `plugins/backend-development/skills/api-design-principles` | `4bde3168b43c` | MIT |
| `supabase-postgres-best-practices` | https://github.com/supabase/agent-skills · `skills/supabase-postgres-best-practices` | `c9be0e931b79` | MIT |
| `frontend-design` | https://github.com/anthropics/skills · `skills/frontend-design` | `2c5958ecac7c` | Apache-2.0 |
| `shadcn` | https://github.com/shadcn-ui/ui · `skills/shadcn` | `8ab27715521c` | MIT |
| `vercel-react-best-practices` | https://github.com/vercel-labs/agent-skills · `skills/react-best-practices` | `1a2c79d4e6c4` | MIT (khai trong SKILL.md, nguồn không kèm file giấy phép) |
| `prisma-client-api` | https://github.com/prisma/skills · `prisma-client-api` | `8ea289b730c2` | MIT |
| `playwright-cli` | https://github.com/microsoft/playwright-cli · `skills/playwright-cli` | `c872a33cec77` | Apache-2.0 |
| `a11y-debugging` | https://github.com/ChromeDevTools/chrome-devtools-mcp · `skills/a11y-debugging` | `ab911a6dd71e` | Apache-2.0 |

Đã sửa so với bản gốc, để ví dụ không bị nhận nhầm là bí mật (bộ lọc trong `api/secret_filter.py` chặn cả phiên bản agent):

- `playwright-cli/SKILL.md`: biến ví dụ `TOKEN` đổi thành `SESSION`.
- `api-design-principles/references/details.md`: tham số ví dụ `password` đổi thành `password_hash`.

Sửa file trong một skill thì cập nhật `sha256` của skill đó trong `config/skills.yaml`; `backend/tests/context/test_builtin_skills.py` kiểm điều này.
