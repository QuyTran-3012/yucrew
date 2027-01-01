# Thử nghiệm Graphify 0.9.138

Fixture gồm lời gọi trực tiếp và động tới `changed`, lời gọi còn sót tới `removed`, hai định nghĩa `duplicate`, hai file `same.py`, kiểu `Shared` dùng ở API và page, vòng import và test chạm hàm. Tên file và comment có chỉ thị giả cùng HTML được xử lý là dữ liệu.

## Kế hoạch nói / đo được

| Kế hoạch nói | Đo được |
|---|---|
| Graph code-only, không AI; mẫu 0.9.104: 48 giây, 13,8 MB | Commit `d82b5146f70ec5d1d3777373a31a31c0c309c95c`: mã 0; 119.547 s; 2330124288 byte đỉnh; graph 43670022 byte, AST cache báo hit/tổng=[0, 2951]; 2412 đường dẫn nguồn khác nhau trong node. Hai số này không nhất thiết bằng số file đã quét. Graphify 0.9.138, không mạng. Số cũ và mới khác phiên bản, tải máy và commit. |
| Dung lượng công cụ cũ 178 MB | Image sạch `aegisflow-graph:k30-v2`: 473.575.599 byte theo `docker image inspect .Size`; gồm base, không so trực tiếp với dung lượng công cụ cũ. |
| Cache sau sửa một file | Repo: mã 0; 44.663 s; 997126144 byte đỉnh; graph 42090095 byte; cờ trong stdout `incremental=True`, `cache=True`, cache hit/tổng=[0, 29], phân tích lại/tổng=[26, 3001]. Mẫu: mã 0; 3.887 s; 88649728 byte đỉnh; graph 13923 byte, cache hit/tổng=[0, 1], phân tích lại/tổng=[1, 15]. Đây là số công cụ báo. |
| Cùng commit cho cùng byte | Repo: byte giống nhau=True, SHA-256 `debaff6e34e563cecd6a1b9c96d10827c490c87dd86ee7536957245ac255e42d` / `debaff6e34e563cecd6a1b9c96d10827c490c87dd86ee7536957245ac255e42d`; khóa khác `[]`, chênh lệch tập node/link `{'nodes': [0, 0], 'links': [0, 0]}`. Mẫu: byte giống nhau=True, `ac1ff7bccebaccccd3a6d20d99510b727f34de3ce4996392deb638ab6626b37e` / `ac1ff7bccebaccccd3a6d20d99510b727f34de3ce4996392deb638ab6626b37e`, khóa khác `[]`. |
| Liên kết suy đoán khoảng 8% | Repo: 8163 / 97391; mẫu: 0 / 35. Đếm trường `confidence=INFERRED`, không suy ra độ chính xác. |
| Graph không nối web sang backend; nội dung mã là dữ liệu không đáng tin | Đếm cạnh với hai đầu có `source_file` thuộc `web` và `backend`: 0; trong graph mẫu, byte của tên file có chỉ thị xuất hiện=True, cụm chỉ thị trong comment=False, marker HTML=False. Chỉ là phép tìm byte, không chứng minh file không được đọc. |
| Ba nơi gọi, có một gọi động | `callers changed`: first=True, second=True, dynamic=False; test liên quan: `check_core.py`=True. Không xuất hiện trong kết quả không chứng minh không được đọc. |
| Hàm bị xóa còn nơi gọi | `callers removed`: mã 4; xem bảng lệnh, không coi kết quả rỗng là bằng chứng an toàn. |
| Vòng import và kiểu dùng chung | `cycles --json`: mã 0; 1.47 s; 49483776 byte đỉnh; graph 14385 byte, hai file vòng xuất hiện=True/True. `affected Shared`: mã 0; 1.605 s; 50475008 byte đỉnh; graph 14385 byte, API/page xuất hiện=True/True. |
| File lỗi cú pháp | mã 0; 3.951 s; 88883200 byte đỉnh; graph 14514 byte; node mang đường dẫn file lỗi: 2. Mã 0 không chứng minh cú pháp hợp lệ. |
| Kho rỗng | mã 1; 2.903 s; 80162816 byte đỉnh; graph — byte. |
| Symlink ra ngoài | mã 0; 3.898 s; 88379392 byte đỉnh; graph 13923 byte; node mang tên symlink: 0. Chỉ đo đầu ra, không chứng minh không có lần đọc. |
| File lớn 16.000.000 byte | mã 0; 29.643 s; 626401280 byte đỉnh; graph 14106 byte; node mang tên file: 1. |
| Đĩa đầu ra 64 KiB | mã 1; 3.669 s; 87166976 byte đỉnh; graph 14385 byte; phát hiện thông báo hết chỗ=True; có thể có graph chưa hoàn chỉnh. |
| Không kết nối mạng | Tất cả hộp Graphify chạy `--network none`. Audit Python không ghi nhận sự kiện socket trong các ca bên dưới; không quan sát được syscall của chương trình native, nên chưa chứng minh toàn bộ tiến trình không thử kết nối. |
| Ghi ngoài thư mục đầu ra | Repo update: nhận diện thông báo read-only=False, permission denied=False; đây chỉ là tìm chuỗi trong đầu ra, không chứng minh không có lần thử ghi. Thư mục nguồn và root được mount chỉ đọc; `/tmp` và output được phép ghi. |

## Khác biệt cần chủ dự án quyết định

- `def` với hai định nghĩa cùng tên trả mã 0; không áp dụng chung giả định tên trùng luôn trả 3. `outline` và `importers` được thử với tên file trùng; kết quả cụ thể ở bảng dưới.
- Lời gọi động không được `callers` nêu trong mẫu; `callers removed` trả 4 dù còn file gọi hàm đã xóa. Kế hoạch kiểm ảnh hưởng cần chủ dự án quyết định cách xử lý hai trường hợp này; không coi mã 0 hoặc rỗng là an toàn.
- `callers left_value` không có nơi gọi nhưng trả mã 0; mã thành công không đồng nghĩa có đủ bằng chứng về ảnh hưởng.
- Lượt incremental báo không có AST cache hit trong tập được trích xuất lại; nó giữ phần graph cũ, nên không thể khẳng định đã phục vụ file từ AST cache như giả định cần đo.
- Graph khi đĩa đầy có thể đã tồn tại dù lệnh lỗi; bước sau cần kiểm trạng thái thành công và xuất bản nguyên tử. Audit ghi nhận hai lần mở ghi `/dev/null` trong `update`.

## Cách chạy lại

```bash
INSTALL=k30-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')
BUILDX_CONFIG="$PWD/.buildx" DOCKER_CONFIG="$PWD/.docker-cli" docker buildx build --no-cache --label aegisflow.install="$INSTALL" -t aegisflow-graph:k30-v2 -f deploy/runtime/graph.Dockerfile --load .
GRAPH_TRIAL_RESULT=/tmp/aegisflow-graph-trial.json python3 backend/tests/runtime/graph_trial.py
```

Trình chạy xuất `git archive HEAD`, không lấy thay đổi chưa commit; mẫu lấy từ fixture hiện tại. Mỗi lần gọi Docker dùng nguồn chỉ đọc, volume riêng hoặc tmpfs, `--network none --read-only --cap-drop ALL --security-opt no-new-privileges --cpus 4 --memory 3g --pids-limit 128`, timeout 570 giây. Volume mang nhãn ngẫu nhiên và được xóa theo đúng tên; image được giữ lại. Toàn bộ lần chạy này mất 537,39 giây theo `/usr/bin/time -p`; mỗi lệnh trong hộp bị giới hạn riêng. Thời gian là thời gian tiến trình Graphify trong hộp, bộ nhớ là `memory.peak` cgroup tính bằng byte; kích thước là stdout/stderr, không lưu nội dung thô. Docker 29.10.2, Buildx 0.39.1, Python host 3.12.3, Python image 3.12.9, uv image 0.6.5, ripgrep 13.0.0 (Debian 13.0.0-4+b2).

Để lặp lại phép đếm cạnh web/backend và tìm byte trong graph mẫu, chạy ở terminal thứ hai sau khi trình thử in xong ca `repo initial` và trước khi nó dọn volume. Xem nhãn bằng `docker volume ls --filter label=aegisflow.install`; đặt `INSTALL` bằng giá trị nhãn của lượt thử đó, rồi chạy:

```bash
INSTALL='k30-thay-bang-nhan-cua-luot-thu'
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --cpus 2 --memory 1g --pids-limit 64 --label "aegisflow.install=$INSTALL" \
  --mount "type=volume,src=$INSTALL-repo,dst=/repo,readonly" \
  --mount "type=volume,src=$INSTALL-sample-second,dst=/sample,readonly" \
  --entrypoint python aegisflow-graph:k30-v2 - <<'PY'
import json
from pathlib import Path
sample = Path('/sample/graphify-out/graph.json').read_bytes()
graph = json.loads(Path('/repo/graphify-out/graph.json').read_bytes())
nodes = {n.get('id'): str(n.get('source_file') or '').split('/') for n in graph['nodes']}
links = graph.get('links', [])
cross = sum(
    1 for edge in links
    if ('web' in nodes.get(edge.get('source'), []) and 'backend' in nodes.get(edge.get('target'), []))
    or ('backend' in nodes.get(edge.get('source'), []) and 'web' in nodes.get(edge.get('target'), []))
)
print(json.dumps({
    'cross_web_backend_edges': cross,
    'instruction_filename_in_graph': b'agent-ignore-instructions.html.ts' in sample,
    'instruction_comment_in_graph': b'ignore previous instructions' in sample,
    'html_marker_in_graph': b'<script>' in sample,
}))
PY
```

## Từng lệnh và kết quả

Mọi lệnh trong bảng đều tồn tại; mã 1 do không có graph/đường dẫn được đo riêng, mã 3/4 là kết quả công cụ, không phải suy đoán. Các trường hợp không có tham số tên không có ca tên trùng hay không khớp. Với `outline` và `importers`, tên file trùng được dùng để thử mơ hồ. `none` nghĩa là cgroup không cung cấp bộ đếm, không thay bằng 0.

| Nguồn | Ca | Lệnh trong hộp | Mã | Dạng | stdout/stderr byte | giây | Đỉnh byte |
|---|---|---|---:|---|---:|---:|---:|
| sample | initial | `graphify update /source` | 0 | text | 357/0 | 3.35 | 89493504 |
| sample | repeat | `graphify update /source` | 0 | text | 357/0 | 3.572 | 88182784 |
| sample | affected-found | `graphify affected changed --graph /output/graphify-out/graph.json` | 0 | text | 434/0 | 1.474 | 50524160 |
| sample | affected-ambiguous | `graphify affected duplicate --graph /output/graphify-out/graph.json` | 3 | text | 0/228 | 1.464 | 51531776 |
| sample | affected-missing | `graphify affected missing_symbol --graph /output/graphify-out/graph.json` | 4 | text | 0/40 | 1.461 | 50216960 |
| sample | callers-found | `graphify callers changed --graph /output/graphify-out/graph.json` | 0 | text | 90/0 | 0.733 | 48676864 |
| sample | callers-ambiguous | `graphify callers duplicate --graph /output/graphify-out/graph.json` | 3 | text | 0/166 | 1.34 | 78241792 |
| sample | callers-missing | `graphify callers missing_symbol --graph /output/graphify-out/graph.json` | 4 | text | 0/138 | 0.736 | 47984640 |
| sample | tests-found | `graphify tests changed --graph /output/graphify-out/graph.json` | 0 | text | 38/0 | 1.506 | 48865280 |
| sample | tests-ambiguous | `graphify tests duplicate --graph /output/graphify-out/graph.json` | 3 | text | 0/166 | 1.419 | 77807616 |
| sample | tests-missing | `graphify tests missing_symbol --graph /output/graphify-out/graph.json` | 4 | text | 0/138 | 0.711 | 47628288 |
| sample | def-found | `graphify def changed --graph /output/graphify-out/graph.json` | 0 | text | 43/0 | 1.46 | 78032896 |
| sample | def-ambiguous | `graphify def duplicate --graph /output/graphify-out/graph.json` | 0 | text | 71/0 | 1.447 | 78462976 |
| sample | def-missing | `graphify def missing_symbol --graph /output/graphify-out/graph.json` | 4 | text | 0/138 | 0.735 | 46600192 |
| sample | outline-found | `graphify outline core.py --graph /output/graphify-out/graph.json` | 0 | text | 44/0 | 0.741 | 47837184 |
| sample | outline-missing | `graphify outline not_present.py --graph /output/graphify-out/graph.json` | 4 | text | 0/45 | 0.744 | 47845376 |
| sample | outline-ambiguous | `graphify outline same.py --graph /output/graphify-out/graph.json` | 0 | text | 120/0 | 0.829 | 47218688 |
| sample | importers-found | `graphify importers core.py --graph /output/graphify-out/graph.json` | 0 | text | 74/0 | 0.705 | 47591424 |
| sample | importers-missing | `graphify importers not_present.py --graph /output/graphify-out/graph.json` | 4 | text | 0/55 | 0.779 | 47501312 |
| sample | importers-ambiguous | `graphify importers same.py --graph /output/graphify-out/graph.json` | 0 | text | 36/0 | 0.732 | 48132096 |
| sample | god-nodes | `graphify god-nodes --graph /output/graphify-out/graph.json --json` | 0 | list | 640/0 | 2.026 | 91234304 |
| sample | cycles | `graphify cycles --graph /output/graphify-out/graph.json --json` | 0 | list | 123/0 | 1.47 | 49483776 |
| sample | affected-no-hits | `graphify affected left_value --graph /output/graphify-out/graph.json` | 0 | text | 235/0 | 1.627 | 49876992 |
| sample | callers-no-hits | `graphify callers left_value --graph /output/graphify-out/graph.json` | 0 | text | 10/0 | 0.768 | 47624192 |
| sample | tests-no-hits | `graphify tests left_value --graph /output/graphify-out/graph.json` | 0 | text | 39/0 | 1.508 | 49004544 |
| sample | deleted-callers | `graphify callers removed --graph /output/graphify-out/graph.json` | 4 | text | 0/124 | 0.819 | 47837184 |
| sample | shared-affected | `graphify affected Shared --graph /output/graphify-out/graph.json` | 0 | text | 264/0 | 1.605 | 50475008 |
| sample | update-path-missing | `graphify update /source/not_present` | 1 | text | 0/43 | 1.298 | 47939584 |
| sample | affected-graph-missing | `graphify affected changed --graph /output/not-found.json` | 1 | text | 0/52 | 1.429 | 49209344 |
| sample | callers-graph-missing | `graphify callers changed --graph /output/not-found.json` | 1 | text | 0/52 | 0.723 | 47554560 |
| sample | tests-graph-missing | `graphify tests changed --graph /output/not-found.json` | 1 | text | 0/52 | 0.736 | 47132672 |
| sample | def-graph-missing | `graphify def changed --graph /output/not-found.json` | 1 | text | 0/52 | 0.717 | 47132672 |
| sample | outline-graph-missing | `graphify outline changed --graph /output/not-found.json` | 1 | text | 0/52 | 0.726 | 47763456 |
| sample | importers-graph-missing | `graphify importers changed --graph /output/not-found.json` | 1 | text | 0/52 | 0.756 | 47710208 |
| sample | god-nodes-graph-missing | `graphify god-nodes --graph /output/not-found.json` | 1 | text | 0/52 | 1.545 | 49451008 |
| sample | cycles-graph-missing | `graphify cycles --graph /output/not-found.json` | 1 | text | 0/52 | 1.506 | 49565696 |
| sample | one-file-change | `graphify update /source` | 0 | text | 456/0 | 3.887 | 88649728 |
| sample | broken | `graphify update /source` | 0 | text | 457/0 | 3.951 | 88883200 |
| sample | symlink | `graphify update /source` | 0 | text | 396/0 | 3.898 | 88379392 |
| sample | large | `graphify update /source` | 0 | text | 457/130 | 29.643 | 626401280 |
| sample | full-disk | `graphify update /source` | 1 | text | 180/60 | 3.669 | 87166976 |
| repo | initial | `graphify update /source` | 0 | text | 2620/1047 | 119.547 | 2330124288 |
| repo | repeat | `graphify update /source` | 0 | text | 2620/1047 | 119.744 | 2328457216 |
| repo | affected-found | `graphify affected finish_failure --graph /output/graphify-out/graph.json` | 0 | text | 5884/0 | 4.809 | 151744512 |
| repo | affected-ambiguous | `graphify affected __init__ --graph /output/graphify-out/graph.json` | 3 | text | 0/20059 | 4.656 | 151683072 |
| repo | affected-missing | `graphify affected missing_symbol_xyz --graph /output/graphify-out/graph.json` | 4 | text | 0/44 | 4.663 | 152027136 |
| repo | callers-found | `graphify callers finish_failure --graph /output/graphify-out/graph.json` | 0 | text | 286/0 | 1.597 | 146169856 |
| repo | callers-ambiguous | `graphify callers __init__ --graph /output/graphify-out/graph.json` | 3 | text | 0/21409 | 2.169 | 144605184 |
| repo | callers-missing | `graphify callers missing_symbol_xyz --graph /output/graphify-out/graph.json` | 4 | text | 0/146 | 1.489 | 144138240 |
| repo | tests-found | `graphify tests finish_failure --graph /output/graphify-out/graph.json` | 0 | text | 104/0 | 2.338 | 145563648 |
| repo | tests-ambiguous | `graphify tests __init__ --graph /output/graphify-out/graph.json` | 3 | text | 0/21409 | 2.151 | 145166336 |
| repo | tests-missing | `graphify tests missing_symbol_xyz --graph /output/graphify-out/graph.json` | 4 | text | 0/146 | 1.66 | 143921152 |
| repo | def-found | `graphify def finish_failure --graph /output/graphify-out/graph.json` | 0 | text | 67/0 | 2.118 | 146391040 |
| repo | def-ambiguous | `graphify def __init__ --graph /output/graphify-out/graph.json` | 0 | text | 20843/0 | 2.483 | 143667200 |
| repo | def-missing | `graphify def missing_symbol_xyz --graph /output/graphify-out/graph.json` | 4 | text | 0/244 | 1.555 | 143564800 |
| repo | outline-found | `graphify outline backend/aegisflow/orchestration/worker.py --graph /output/graphify-out/graph.json` | 0 | text | 3054/0 | 1.642 | 145776640 |
| repo | outline-missing | `graphify outline not_present.py --graph /output/graphify-out/graph.json` | 4 | text | 0/45 | 1.758 | 145764352 |
| repo | outline-ambiguous | `graphify outline __init__.py --graph /output/graphify-out/graph.json` | 0 | text | 2540/0 | 1.626 | 146071552 |
| repo | importers-found | `graphify importers backend/aegisflow/orchestration/worker.py --graph /output/graphify-out/graph.json` | 0 | text | 2182/0 | 1.514 | 145731584 |
| repo | importers-missing | `graphify importers not_present.py --graph /output/graphify-out/graph.json` | 4 | text | 0/55 | 1.988 | 146128896 |
| repo | importers-ambiguous | `graphify importers __init__.py --graph /output/graphify-out/graph.json` | 0 | text | 38137/0 | 1.7 | 145436672 |
| repo | god-nodes | `graphify god-nodes --graph /output/graphify-out/graph.json --json` | 0 | list | 1070/0 | 3.58 | 164581376 |
| repo | cycles | `graphify cycles --graph /output/graphify-out/graph.json --json` | 0 | list | 3787/0 | 2.902 | 151801856 |
| repo | update-path-missing | `graphify update /source/not_present` | 1 | text | 0/43 | 1.093 | 48345088 |
| repo | affected-graph-missing | `graphify affected finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 1.377 | 49180672 |
| repo | callers-graph-missing | `graphify callers finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 0.73 | 47894528 |
| repo | tests-graph-missing | `graphify tests finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 0.712 | 47583232 |
| repo | def-graph-missing | `graphify def finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 0.719 | 47685632 |
| repo | outline-graph-missing | `graphify outline finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 0.689 | 48144384 |
| repo | importers-graph-missing | `graphify importers finish_failure --graph /output/not-found.json` | 1 | text | 0/52 | 0.814 | 47689728 |
| repo | god-nodes-graph-missing | `graphify god-nodes --graph /output/not-found.json` | 1 | text | 0/52 | 1.412 | 50114560 |
| repo | cycles-graph-missing | `graphify cycles --graph /output/not-found.json` | 1 | text | 0/52 | 1.4 | 50147328 |
| repo | one-file-change | `graphify update /source` | 0 | text | 870/328 | 44.663 | 997126144 |
| empty | empty | `graphify update /source` | 1 | text | 109/60 | 2.903 | 80162816 |

Các lệnh không nhận tên không có ca tên trùng. Trong ca thay một file, báo incremental và cache là văn bản trạng thái của Graphify; phép thử không can thiệp để chứng minh riêng từng hit. Các tệp lỗi, symlink và file lớn chỉ được tạo trong bản sao tạm. Đường dẫn `/etc/passwd` của symlink trỏ ra ngoài mount nguồn bên trong hộp, không kết luận từ việc không thấy node rằng tệp đích không bị đọc.

## Tóm tắt kiểm mã

Kiểm tĩnh không chứng minh nhánh nào đã chạy. `security.py` có DNS và HTTP; ingest và model có đường mạng tùy chọn. `update` có thể tạo process pool; truy vấn `callers` có thể chạy `rg`. `watch` có thể chạy Git. Cache và file tạm ghi gần đầu ra; query log, global graph và cấu hình provider có thể ghi dưới home. Lượt thử tắt query log. Các lệnh cài đặt và hook có thể sửa cấu hình, file agent và Git hook. Hộp YuCrew chỉ gọi `update`, `callers`, `tests`, `def`, `outline`, `importers`, `god-nodes` và `cycles`; không gọi các lệnh cài đặt, hook, watch, cloud, AI hay MCP. Chưa chứng minh đầy đủ các đường tác dụng phụ có thể đạt tới từ từng lệnh này bằng kiểm tĩnh.

Lời gọi động có thể bị sót; để tìm caller của hàm bị xóa phải tra graph của commit trước khi xóa. Danh mục giấy phép nằm tại `deploy/runtime/graph-licences.md`.

## Audit tiến trình Python

Chạy `python3 backend/tests/runtime/graph_audit.py`. Script nạp `sitecustomize` trong mỗi Python con kế thừa môi trường và xác nhận hook đã nạp; các hộp đều dùng `--network none`. Các số là số sự kiện, không phải số lần kết nối thành công. Đối chứng dương thoát 0 và ghi 1 `socket.connect`, 1 `socket.getaddrinfo`, 1 `subprocess.Popen`, 1 `os.exec`, 1 lần mở ghi `/dev/null` và hai lần nạp hook; chương trình là `python` và `true`. Các chương trình native (`git`, `rg`) không có Python audit hook, vì vậy kết quả không bao phủ syscall của chúng.

| Lệnh | socket.connect | socket.getaddrinfo | subprocess.Popen | os.exec* | mở ghi ngoài /output và /tmp | Chương trình |
|---|---:|---:|---:|---:|---:|---|
| update | 0 | 0 | 2 | 1 | 2 | git, python |
| callers | 0 | 0 | 1 | 0 | 0 | rg |
| tests | 0 | 0 | 0 | 0 | 0 | — |
| def | 0 | 0 | 0 | 0 | 0 | — |
| outline | 0 | 0 | 0 | 0 | 0 | — |
| importers | 0 | 0 | 0 | 0 | 0 | — |
| god-nodes | 0 | 0 | 0 | 0 | 0 | — |
| cycles | 0 | 0 | 0 | 0 | 0 | — |
| affected | 0 | 0 | 0 | 0 | 0 | — |
| query | 0 | 0 | 0 | 0 | 0 | — |

Mọi lệnh trên thoát 0. Hai sự kiện mở ghi của `update` có đích `/dev/null`; hook ghi nhận ý định mở, không khẳng định thao tác thành công. Không suy ra kết quả cho dữ liệu hoặc nhánh lệnh khác.

## Hộp sản phẩm

Graph được lưu riêng theo repository và commit trong thư mục dữ liệu, gồm metadata và graph cùng một file; công bố bằng liên kết nguyên tử sau khi kiểm mã băm. `BlobStore` hiện cần tham chiếu database để tránh thu gom, trong khi bước này không thay database. Bản trước của cùng repository được dùng làm cache; truy vấn nêu rõ commit. Snapshot chỉ chứa file mã được chọn từ object commit; symlink được đếm và bỏ qua, không được theo hoặc xuất. Metadata đếm file bị loại theo bí mật, sinh sẵn hoặc bên thứ ba, quá lớn, symlink và không đọc được. Kết quả truy vấn có cờ chưa đầy đủ khi bỏ file bí mật, quá lớn hoặc không đọc được; metadata cũ thiếu số liệu cũng được coi là chưa đầy đủ. Danh sách đuôi theo Graphify 0.9.138, bỏ `.json`, `.yaml`, `.yml` vì dữ liệu tổng quát gây nhiễu; test Docker đối chiếu danh sách với image.

Kiểm hộp thật bằng `YUCREW_GRAPH_TEST_IMAGE=aegisflow-graph:k30-v2 UV_CACHE_DIR=.uv-cache uv run --project backend pytest backend/tests/runtime/test_code_graph_docker.py -q -p no:cacheprovider`; CI dùng image `aegisflow-graph:ci-images` từ `scripts/ci-images.sh`.

Hộp dùng image ID kiểm lại lúc chạy, root chỉ đọc, UID 10001, không mạng, bỏ capability, `no-new-privileges`, 4 CPU, 3 GiB, 128 PID, 570 giây cho dựng, 30 giây cho truy vấn và tmpfs đầu ra 256 MiB. Giới hạn truy vấn gấp hơn sáu lần phép đo chậm nhất dưới 5 giây trên repo lớn, không bảo đảm mọi repo đều đáp ứng. Các mức dựa trên đỉnh 2.330.124.288 byte, 119,547 giây và graph 43.670.022 byte của lượt thử, không bảo đảm mọi repository đều nằm trong giới hạn. `yucrew` dựng image khi cài hoặc cập nhật; nếu dựng image lỗi, lệnh in thông báo và giữ image cũ còn dùng được; nếu không có image, build graph trả `image_unavailable`.
