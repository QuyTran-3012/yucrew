# Tri thức và bài học sau merge

Tài liệu cho chủ dự án: bài học sinh ra từ đâu, duyệt, xuất bản, thu hồi, nhập corpus và bật
truy hồi. **Truy hồi mặc định tắt và nên để tắt** (xem [Chất lượng tìm kiếm](#chất-lượng-tìm-kiếm)).

## Chức năng làm gì và không làm gì

- Sau một merge đã xác minh, bước `learn` cất bài học thành bản nháp của đúng project đó.
- Bạn duyệt và xuất bản. Khi truy hồi bật, tối đa ba đoạn khớp từ khóa được đưa vào prompt của
  `intake`, `plan`, `reproduce`, `ui_design`, `ui_prototype`, `implement`, `review`
  (`config/knowledge.yaml`, mỗi stage tối đa 2000 token cho phần này).
- Đoạn nằm ở phần **dữ liệu** của prompt, không phải phần rule: không thêm quyền, không đổi rule.
- Manifest của lượt ghi mã nguồn, version, digest, điểm và lý do bỏ qua (nếu có).

Không làm: không tự duyệt hay tự xuất bản; không sửa `AGENTS.md`, rule hay skill (đề xuất sửa chỉ
được hiện ra để bạn tự áp); `learn` không chạy Git và không tạo thao tác ngoài; project này không
thấy nguồn của project khác.

## Bài học đến từ đâu

Bước `learn` đọc `lessons.json` của agent. Chữ giống secret bị che. Đề nghị `global` vẫn nằm trong
project, chỉ được gắn ghi chú. Bài trùng (cùng project, so sau khi bỏ hoa thường, dấu, dấu câu) không
tạo bản mới mà thêm nguồn gốc vào bản có sẵn.

Một merge có thể không cho bài nào:

- Merge không ở trạng thái `verified` (ví dụ `external_unverified`) hoặc biên nhận merge không
  còn hiệu lực.
- `lessons.json` rỗng.
- Giới hạn: tối đa 10 bài mỗi lượt, mỗi bài tối đa 2000 ký tự; bài chỉ còn dấu câu hay dòng đã
  che bị loại.
- Bài đã có (chỉ thêm nguồn gốc) hoặc đã bị thu hồi (không tạo lại).
- Cùng request, merge và bộ phân tích đã học rồi (job phát lại không tạo bài thứ hai).

**Không đọc được repository** (không có clone hay object của head đã merge) vẫn tạo bản nháp,
nhưng bài không có stack, không được so với rule và không xuất bản được (`index_failed`). Event
`knowledge.lessons_proposed` ghi `repositoryRead: false` cùng các số đếm.

**Trái rule của repository:** bài có khối ```` ```aegisflow ```` đặt một khóa khác giá trị với rule
bắt buộc (`AGENTS.md`, `CLAUDE.md`, file được import) dừng ở `pending`, kèm lý do dạng
`rule_conflict: <khóa> <file>:<dòng>`. Chỉ so được dạng khối này: câu văn thường trái rule thì
hệ thống **không** phát hiện, bạn phải đọc khi duyệt.

## Vòng đời

```text
draft ──submit──> pending ──approve──> approved ──publish──> published
(mọi trạng thái) ──revoke──> revoked
```

Chỉ **chủ dự án** chạy được lệnh; người quản lý chỉ xem (lệnh trả `owner_required`, với kho dùng
chung là `not_found`). API: `/api/v1/projects/{project_id}/knowledge/...` cho project,
`/api/v1/knowledge/...` cho kho dùng chung. Mỗi lệnh gửi `revision` và `digest` bạn vừa xem, kèm
`If-Match` và `Idempotency-Key`.

Trên console, mở màn **Knowledge**: tab chờ bạn, tab của project, tab dùng chung và tab đề xuất. Màn này
làm được mọi lệnh dưới đây và hiện phép so với bản trước. Khung xem ngữ cảnh của mỗi lượt chạy liệt kê
các đoạn đã đưa vào prompt.

| Lệnh (`POST`) | Tác dụng |
| --- | --- |
| `sources/{id}/drafts` | Bản nháp mới từ tiêu đề, thẻ, nội dung bạn sửa; giữ nguồn gốc. Không đổi được stack |
| `versions/{id}/submit` | `draft` sang `pending` |
| `versions/{id}/approve` | `pending` sang `approved` |
| `versions/{id}/publish` | Thành bản đang phục vụ của nguồn. Cần thêm `sourceRevision`; chưa đo thì `acceptUnmeasured: true` |
| `versions/{id}/share` | Chỉ từ project: chép sang nguồn dùng chung mới, là **nháp**, phải submit, approve, publish lại |
| `versions/{id}/revoke`, `sources/{id}/revoke` | Thu hồi một version hoặc cả nguồn, kèm `reason` |

Chỉ bản đã xuất bản và đang được nguồn trỏ tới mới vào prompt. Bản dùng chung trùng nội dung với
bản của project thì project đó chỉ nhận bản của mình.

## Thu hồi: `rights` và `outdated`

Không có lệnh hoàn tác. Thu hồi bản đang phục vụ thì nguồn ngừng phục vụ, không lùi về bản cũ.

| | `outdated` (nội dung cũ) | `rights` (mất quyền dùng) |
| --- | --- | --- |
| Lượt mới | Không còn đoạn đó | Không còn đoạn đó |
| Lượt đang chạy đã nhận đoạn | Chạy tiếp, kết quả được nhận | Kết quả bị từ chối; hết lease thì stage được phát lại, không kèm đoạn |
| Bản đã chép sang kho dùng chung | Giữ nguyên, thu hồi riêng nếu cần | Bị thu hồi theo, kể cả bản chép của bản chép |

Bản đã thu hồi là `outdated` vẫn nâng được thành `rights`. Với `rights`, mọi lượt đang chạy của
request bị ảnh hưởng đều bị rút quyền ghi.

## Nhập corpus đầu tiên

```bash
set -a; . /etc/aegisflow/api.env; set +a
/opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli knowledge-import --corpus <thư mục corpus>
```

Lệnh in `added=N unchanged=M skipped=K` (`skipped` là mục corpus ghi đã thu hồi). Mọi mục thành
**bản nháp**, kể cả khi file ghi `state: approved`; ghi tất cả hoặc không ghi gì; chạy lại không
thêm hàng. Cần đã chạy `owner-init`.

`evals/retrieval/1` là corpus thử, **chưa được chủ dự án duyệt**, và nhập thẳng sẽ bị từ chối
(`missing`) vì các mục thuộc project giả `demo` và `other`. Muốn dùng: chép thư mục ra ngoài,
trong `entries/` xóa các mục `project_id: other` và đổi `project_id: demo` thành `null` (dùng
chung) hoặc mã project thật (in ra bởi `project-create`), giữ `queries.yaml`, rồi đọc từng mục
trước khi duyệt. Đã thử trên database test với `null`: lần đầu `added=15 unchanged=0 skipped=2`,
chạy lại `added=0 unchanged=15 skipped=2`.

## Bật truy hồi

Đặt `YUCREW_KNOWLEDGE=on` (mặc định `off`) trong **cả** `/etc/aegisflow/api.env` và
`worker.env`, cùng giá trị, rồi khởi động lại `aegisflow-api` và `aegisflow-worker`.

Công tắc (và cấu hình stage) nằm trong version được đánh giá, nên đổi nó là **đổi version**. Nếu
đã chọn một version, lượt mới sẽ chờ tới khi bạn kích hoạt lại: làm theo
[Đánh giá và phát hành](evaluation.md). API và worker lệch giá trị thì version API cho kích hoạt
không phải version worker nạp.

## Chất lượng tìm kiếm

Chạy từ thư mục mã (không cần database):

```bash
backend/.venv/bin/python -m aegisflow.knowledge.retrieval
```

Đo ngày 2026-12-25 trên `evals/retrieval/1`:

| Cách tìm | Hit@3 | Trả lời thừa cho câu không có đáp án | Rò rỉ |
| --- | --- | --- | --- |
| Không truy hồi | 0/10 | 0/8 | 0 |
| Từ khóa (BM25) | 5/10 | 1/8 | 0 |

Mốc của kế hoạch là Hit@3 9/10, **chưa đạt**: khuyến nghị để tắt. Số trong
`evals/retrieval/1/README.md` là lần đo đầu, trước khi đổi cách tìm.

## Giới hạn

- Chỉ tìm bằng từ khóa: hỏi bằng cách diễn đạt khác có thể không ra.
- Nguồn không có stack không bao giờ được đưa vào prompt. Chỉ ngôn ngữ và framework nhận diện
  được mới tính; hiện ngôn ngữ chỉ có `python` và `typescript`.
- Bài học của repository không nhận diện được stack nào thì **không xuất bản được**
  (`index_failed`), và chưa có lệnh sửa stack.
- Nguồn có dải version cho một ngôn ngữ không bao giờ khớp (hệ thống không biết version ngôn ngữ).
- Chưa lệnh đánh giá nào ghi kết quả cho digest tri thức, nên mọi lần xuất bản đều là "chưa đo".
- Nội dung đã thu hồi vì `rights` vẫn còn trong database và chủ dự án vẫn đọc được.

## Mã từ chối và cách xử lý

| Mã (HTTP) | Nghĩa và việc cần làm |
| --- | --- |
| `missing` (404) | Không có, hoặc thuộc phạm vi khác. Kiểm project và id |
| `owner_required` (403), `not_owner` (403) | Đăng nhập bằng chủ dự án |
| `stale` (412), `stale_digest`, `stale_revision` (412), `precondition_required` (428) | Tải lại, xem bản mới rồi gửi lại với `If-Match` |
| `idempotency_conflict` (409) | Dùng `Idempotency-Key` mới cho nội dung mới |
| `not_draft`, `not_pending`, `not_approved` (409) | Version không ở đúng bước; xem trạng thái hiện tại |
| `revoked` (409) | Đã thu hồi; không mở lại được |
| `already_shared` (409) | Đã có bản chép chưa thu hồi; dùng bản đó |
| `not_measured` (422) | Gửi `acceptUnmeasured: true` nếu bạn chấp nhận |
| `evaluation_not_passed` (422) | Có kết quả đánh giá không đạt cho đúng digest; sửa nội dung thành bản mới |
| `index_failed` (422) | Bộ tìm kiếm không nhận bản này, thường do nguồn không có stack. Bản đang phục vụ giữ nguyên |
| `lesson_not_shareable` (422) | Bài học không được tạo thẳng ở kho dùng chung; dùng `share` |

Lệnh nhập (in ra stderr): `invalid_corpus` (sai định dạng; mỗi mục 60 đến 200 từ, đủ trường,
`queries.yaml` chỉ nhắc mục có thật), `source_changed` (đổi stack, dải version hay loại của nguồn đã
nhập), `content_changed` (sửa nội dung mà không tăng `version`), `version_exists` (version nhỏ hơn bản
đã có), `revoked`, `missing` (project không tồn tại).

Trong manifest của lượt, đoạn bị bỏ ghi lý do: `token_limit`, `window` (hết chỗ), `revoked`,
`missing`, `stale_digest` (đổi giữa lúc chọn và lúc ghim).
