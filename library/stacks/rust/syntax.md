# Cú pháp

Rust 1.100.1, edition 2024; Axum 0.8.9, Tokio 1.55.1. `cargo check --offline`; route còn chạy bằng `cargo run --offline`.

### Tham số route
Từ: Axum 0.8. Nguồn: [1].
```rust good
fn main(){let _=axum::Router::<()>::new().route("/{id}",axum::routing::get(|| async {}));}
```
```rust old
fn main(){let _=axum::Router::<()>::new().route("/:id",axum::routing::get(|| async {}));}
```
Công cụ báo: cả hai compile; old panic khi chạy.

### Wildcard route
Từ: Axum 0.8. Nguồn: [1].
```rust good
fn main(){let _=axum::Router::<()>::new().route("/{*path}",axum::routing::get(|| async {}));}
```
```rust old
fn main(){let _=axum::Router::<()>::new().route("/*path",axum::routing::get(|| async {}));}
```
Công cụ báo: cả hai compile; old panic khi chạy.

### Server
Từ: Axum 0.8. Nguồn: [2].
```rust good
async fn f(l:tokio::net::TcpListener,a:axum::Router){axum::serve(l,a).await.unwrap();} fn main(){}
```
```rust old
fn main(){let _=axum::Server::bind;}
```
Công cụ báo: E0433.

### Extractor
Từ: Axum 0.8. Nguồn: [1].
```rust good
use axum::extract::FromRequestParts;
use axum::http::request::Parts;
struct X;
impl<S:Send+Sync> FromRequestParts<S> for X {type Rejection=(); async fn from_request_parts(_: &mut Parts,_:&S)->Result<Self,()>{Ok(X)}} fn main(){}
```
```rust old
use axum::async_trait; fn main(){}
```
Công cụ báo: E0432.

### Pattern mượn
Từ: edition 2024. Nguồn: [3].
```rust good
fn main(){let [x]=&[1u8]; let _=x;}
```
```rust old
fn main(){let [ref x]=&[1u8]; let _=x;}
```
Công cụ báo: không cho `ref` trong pattern mượn ngầm.

### Unsafe trong hàm unsafe
Từ: edition 2024. Nguồn: [4].
```rust good
unsafe fn f(p:*const u8)->u8{unsafe{p.read()}} fn main(){}
```
```rust old
#![deny(unsafe_op_in_unsafe_fn)] unsafe fn f(p:*const u8)->u8{p.read()} fn main(){}
```
Công cụ báo: E0133 khi deny lint; cần chứng minh con trỏ hợp lệ.

### Async trait và dyn
Từ: Rust 1.75. Nguồn: [5].
```rust good
trait Read{async fn read(&self)->u8;} fn main(){}
```
```rust old
trait Read{async fn read(&self)->u8;} fn f(_:Box<dyn Read>){} fn main(){}
```
Công cụ báo: E0038; native async trait không tự hỗ trợ dyn.

### Nhánh let-else
Từ: Rust 1.65. Nguồn: [6].
```rust good
fn f(v:Option<u8>){let Some(n)=v else{return;};let _=n;} fn main(){}
```
```rust old
fn f(v:Option<u8>){let Some(n)=v else{0};let _=n;} fn main(){}
```
Công cụ báo: E0308; else phải thoát.

## Nguồn
[1] https://tokio.rs/blog/2025-01-01-announcing-axum-0-8-0
[2] https://docs.rs/axum/latest/axum/
[3] https://doc.rust-lang.org/edition-guide/rust-2024/match-ergonomics.html
[4] https://doc.rust-lang.org/edition-guide/rust-2024/unsafe-op-in-unsafe-fn.html
[5] https://blog.rust-lang.org/2023/12/21/async-fn-rpit-in-traits/
[6] https://blog.rust-lang.org/2022/11/03/Rust-1.65.0/
Truy cập: 2026-12-27.
