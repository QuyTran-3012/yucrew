Đã kiểm: CPython 3.12.3; Ruff 0.17.8, `--isolated --target-version py312`. Hai dạng đều chạy.

### Danh sách kiểu
Từ: 3.9. Nguồn: [1].
```python good
x: list[str] = ["a"]
```
```python old
from typing import List
x: List[str] = ["a"]
```
Công cụ báo: UP006,UP035.

### Kiểu tùy chọn
Từ: 3.10. Nguồn: [1].
```python good
x: str | None = None
```
```python old
from typing import Optional
x: Optional[str] = None
```
Công cụ báo: UP045.

### Alias kiểu
Từ: 3.12. Nguồn: [2].
```python good
type Names = list[str]

```
```python old
from typing import TypeAlias
Names: TypeAlias = list[str]

```
Công cụ báo: UP040.

### Hàm generic
Từ: 3.12. Nguồn: [2].
```python good
def first[T](x: list[T]) -> T: return x[0]

```
```python old
from typing import TypeVar
T = TypeVar("T")
def first(x: list[T]) -> T: return x[0]

```
Công cụ báo: UP047.

### UTC có múi
Từ: 3.12. Nguồn: [3].
```python good
from datetime import datetime, UTC
assert datetime.now(UTC).tzinfo is UTC
```
```python old
from datetime import datetime
assert datetime.utcnow().tzinfo is None
```
Công cụ báo: DTZ003; DeprecationWarning.

### Deadline một khối
Từ: 3.11. Nguồn: [4]. `wait_for` bao một awaitable; timeout bao cả khối.
```python good
import asyncio
async def main():
    async with asyncio.timeout(1): await asyncio.sleep(0)
asyncio.run(main())
```
```python old
import asyncio
async def work(): await asyncio.sleep(0)
async def main(): await asyncio.wait_for(work(), 1)
asyncio.run(main())
```
Công cụ báo: không công cụ nào báo.

### Nhóm task
Từ: 3.11. Nguồn: [4]. Khi một task lỗi, `gather` mặc định không hủy các task cùng nhóm; TaskGroup hủy chúng.
```python good
import asyncio
async def main():
    async with asyncio.TaskGroup() as g: g.create_task(asyncio.sleep(0))
asyncio.run(main())
```
```python old
import asyncio
async def main(): await asyncio.gather(asyncio.sleep(0))
asyncio.run(main())
```
Công cụ báo: không công cụ nào báo.

### Chạy event loop
Từ: 3.7. Nguồn: [4].
```python good
import asyncio
async def main(): return 1
assert asyncio.run(main()) == 1
```
```python old
import asyncio
async def main(): return 1
loop = asyncio.get_event_loop()
assert loop.run_until_complete(main()) == 1
loop.close()
```
Công cụ báo: DeprecationWarning.

### Chuỗi enum
Từ: 3.11. Nguồn: [5].
```python good
from enum import StrEnum
class State(StrEnum): READY = "ready"

```
```python old
from enum import Enum
class State(str, Enum): READY = "ready"

```
Công cụ báo: không công cụ nào báo.

### Kiểu Self
Từ: 3.11. Nguồn: [1].
```python good
from typing import Self
class Box:
    def copy(self) -> Self: return self

```
```python old
from typing import TypeVar
T = TypeVar("T", bound="Box")
class Box:
    def copy(self: T) -> T: return self

```
Công cụ báo: không công cụ nào báo.

## Nguồn
Ruff: https://docs.astral.sh/ruff/rules/{tên}/ với tên lần lượt cho UP006, UP035, UP045, UP040, UP047, DTZ003: non-pep585-annotation, deprecated-import, non-pep604-annotation-optional, non-pep695-type-alias, non-pep695-generic-function, call-datetime-utcnow.
[1] https://docs.python.org/3.12/library/typing.html
[2] https://docs.python.org/3.12/whatsnew/3.12.html
[3] https://docs.python.org/3.12/library/datetime.html
[4] https://docs.python.org/3.12/library/asyncio-task.html
[5] https://docs.python.org/3.12/library/enum.html
Truy cập: 2026-12-28.
