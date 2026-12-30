# Cú pháp

CPython 3.12.3, SQLAlchemy 2.1.10, Alembic 1.20.1; `python -W always`, SQLite tạm. Mỗi khối chạy riêng sau setup dưới đây. `AsyncSession` cần gói `greenlet` (thử 3.5.6 với psycopg): đọc quan hệ chưa tải hoặc entity hết hạn sau commit báo MissingGreenlet.
```python
from sqlalchemy import *
from sqlalchemy.orm import *
class Base(DeclarativeBase): pass
class U(Base):
 __tablename__ = "u"
 id: Mapped[int] = mapped_column(primary_key=True)
 name: Mapped[str] = mapped_column()
class O(Base):
 __tablename__="o"
 id: Mapped[int] = mapped_column(primary_key=True)
 uid: Mapped[int] = mapped_column(ForeignKey("u.id"))
U.orders = relationship(O)
e = create_engine("sqlite://")
Base.metadata.create_all(e)
s = Session(e)
s.add(U(id=1, name="a")); s.commit()
```

### Select entity
Từ: 2.0. Nguồn: [1].
```python good
select(U)
```
```python old
select([U])
```
Công cụ báo: ArgumentError.

### Lấy theo khóa chính
Từ: 1.4. Nguồn: [1].
```python good
assert s.get(U, 1).name == "a"
```
```python old
assert s.query(U).get(1).name == "a"
```
Công cụ báo: LegacyAPIWarning.

### Thêm entity async
Từ: 1.4. Nguồn: [1].
```python good
from sqlalchemy.ext.asyncio import AsyncSession
AsyncSession().add(U(id=2))
```
```python old
import asyncio
from sqlalchemy.ext.asyncio import AsyncSession
async def f(): await AsyncSession().add(U(id=2))
asyncio.run(f())
```
Công cụ báo: TypeError; `add` không phải coroutine.

### Lấy entity từ kết quả
Từ: 1.4.24. Nguồn: [1].
```python good
assert s.scalars(select(U)).one().name == "a"
```
```python old
assert s.execute(select(U)).one().name == "a"
```
Công cụ báo: AttributeError.

### SQL văn bản
Từ: 2.0. Nguồn: [1].
```python good
s.execute(text("select :n"), {"n": 3})
```
```python old
s.execute("select 3")
```
Công cụ báo: ArgumentError.

### Thực thi trên engine
Từ: 2.0. Nguồn: [1].
```python good
with e.connect() as c: c.execute(text("select 1"))
```
```python old
e.execute(text("select 1"))
```
Công cụ báo: AttributeError.

### Commit giao dịch
Từ: 2.0. Nguồn: [1].
```python good
with e.begin() as c: c.execute(text("insert into u values (2, 'b')"))
assert s.get(U, 2) is not None
```
```python old
with e.connect() as c: c.execute(text("insert into u values (2, 'b')"))
assert s.get(U, 2) is not None
```
Công cụ báo: AssertionError.

### Khai báo kiểu
Từ: 2.0. Nguồn: [1].
```python good
class V(Base):
 __tablename__="v"
 id: Mapped[int] = mapped_column(primary_key=True)
```
```python old
class V(Base):
 __tablename__="v"
 id: int = mapped_column(primary_key=True)
```
Công cụ báo: MappedAnnotationError.

### Tải collection join
Từ: 2.0. Nguồn: [1].
```python good
s.scalars(select(U).options(joinedload(U.orders))).unique().all()
```
```python old
s.scalars(select(U).options(joinedload(U.orders))).all()
```
Công cụ báo: InvalidRequestError.

### Lớp gốc
Từ: 2.0. Nguồn: [1].
```python good
class Root(DeclarativeBase): pass
```
```python old
from sqlalchemy.ext.declarative import declarative_base
Root = declarative_base()
```
Công cụ báo: MovedIn20Warning.

### Autoflush với SQL văn bản
Từ: 2.1. Nguồn: [1].
```python good
s.add(U(id=2, name="b"))
assert s.scalar(text("select count(*) from u")) == 2
```
```python old
s.add(U(id=2, name="b"))
assert s.scalar(text("select count(*) from u")) == 1
```
Công cụ báo: cũ AssertionError; bản 2.0 không tự flush ở đây.

## Nguồn
[1] Báo cáo `sqlalchemy.md`, các phần Cú pháp và Thay đổi giữa các phiên bản; truy cập 2026-12-28.
