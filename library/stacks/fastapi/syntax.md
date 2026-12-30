# Cú pháp

CPython 3.12.3, FastAPI 0.168.4, Pydantic 2.14.4; `python -W always`. Pydantic bỏ kiểu cũ ở V3.

### Dependency
Từ: 0.95.1. Nguồn: [1].
```python good
from typing import Annotated
from fastapi import Depends
def dep(): pass
def f(x: Annotated[int, Depends(dep)]): pass
```
```python old
from fastapi import Depends
def dep(): pass
def f(x: int = Depends(dep)): pass
```
Công cụ báo: không báo

### Đọc và xuất model
Từ: 2.0. Nguồn: [3].
```python good
from pydantic import BaseModel
class M(BaseModel): pass
M.model_validate({}).model_dump()
```
```python old
from pydantic import BaseModel
class M(BaseModel): pass
M.parse_obj({}).dict()
```
Công cụ báo: PydanticDeprecatedSince20.

### Field validator
Từ: 2.0. Nguồn: [3].
```python good
from pydantic import BaseModel, field_validator
class M(BaseModel):
 x: int
 @field_validator("x")
 def check(cls, v): return v
```
```python old
from pydantic import BaseModel, validator
class M(BaseModel):
 x: int
 @validator("x")
 def check(cls, v): return v
```
Công cụ báo: PydanticDeprecatedSince20.

### Model validator
Từ: 2.0. Nguồn: [3].
```python good
from pydantic import BaseModel, model_validator
class M(BaseModel):
 x: int
 @model_validator(mode="after")
 def check(self): return self
```
```python old
from pydantic import BaseModel, root_validator
class M(BaseModel):
 x: int
 @root_validator(skip_on_failure=True)
 def check(cls, v): return v
```
Công cụ báo: PydanticDeprecatedSince20.

### Cấu hình model
Từ: 2.0. Nguồn: [3]. `orm_mode` đổi tên, giữ tên cũ là mất tác dụng.
```python good
from pydantic import BaseModel, ConfigDict
class M(BaseModel):
 model_config = ConfigDict(extra="forbid", from_attributes=True)
```
```python old
from pydantic import BaseModel
class M(BaseModel):
 class Config: extra = "forbid"; orm_mode = True
```
Công cụ báo: PydanticDeprecatedSince20.

### Vòng đời ứng dụng
Từ: 0.93. Nguồn: [2].
```python good
from contextlib import asynccontextmanager
from fastapi import FastAPI
@asynccontextmanager
async def lifespan(app): yield
app = FastAPI(lifespan=lifespan)
```
```python old
from fastapi import FastAPI
app = FastAPI()
@app.on_event("startup")
async def start(): pass
```
Công cụ báo: DeprecationWarning.

### Ràng buộc chuỗi
Từ: 2.0. Nguồn: [3].
```python good
from typing import Annotated
from pydantic import StringConstraints
Code = Annotated[str, StringConstraints(pattern="^a")]
```
```python old
from pydantic import constr
Code = constr(regex="^a")
```
Công cụ báo: TypeError.

### Gọi app trong test
Từ: httpx 0.28. Nguồn: [4].
```python good
import httpx
from fastapi import FastAPI
c = httpx.AsyncClient(transport=httpx.ASGITransport(app=FastAPI()))
```
```python old
import httpx
from fastapi import FastAPI
c = httpx.AsyncClient(app=FastAPI())
```
Công cụ báo: TypeError. Transport không chạy lifespan.

## Nguồn
[1] https://fastapi.tiangolo.com/tutorial/dependencies/
[2] https://fastapi.tiangolo.com/advanced/events/
[3] https://docs.pydantic.dev/latest/migration/
[4] https://www.python-httpx.org/advanced/transports/
Truy cập: 2026-12-28.
