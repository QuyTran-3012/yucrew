## 5. Errors and panics

Pick the mechanism by contract:

| Situation | Use |
|---|---|
| Absence is normal (`first()`, `checked_add`) | `Option<T>` |
| The caller may need to know what went wrong | `Result<T, E>` |
| A bug or violated invariant inside your code | `panic!` / `assert!` / `expect("why")` |

**Panics are not exceptions.** A panic means "stop now". Never use one to report bad
input, never rely on `catch_unwind` for control flow (it does nothing under
`panic = "abort"` and can leave state inconsistent), and never catch a panic and continue
inside a library. Where a panicking convenience is justified, pair it with a fallible API
(`v[i]` / `v.get(i)`, `new` / `try_new`) and document it under `# Panics`.

**Every intentional panic carries a message with the relevant values:**
`assert!(buf.len() >= HEADER, "buffer too small: {} bytes", buf.len())`,
`expect("config is loaded before workers start")`. Prefer `expect("reason")` to
`unwrap()`. Don't restate the condition as the message.

**Pattern-match instead of check-then-unwrap:** `if let Some(v) = opt { .. }` or
`let Some(v) = opt else { return .. };`, never `if opt.is_some() { opt.unwrap() }`.

**Lock poisoning is fatal:** `.lock().expect("lock poisoned")`. Don't recover with
`into_inner`.

**Library error types** (any `E` in a public `Result`):

- Implement `std::error::Error` (which requires `Debug` + `Display`), be
  `Send + Sync + 'static`, and implement `source()` for wrapped causes. Never use `()`,
  `String`, or `Box<dyn Error>` as a library's public error type.
- `Display` messages are lowercase, concise, and have no trailing punctuation:
  `"invalid header length"`.
- Implement `From<Upstream>` so `?` converts. Use `map_err` only for foreign errors or
  to add context.
- Two sound shapes: an enum with one variant per cause (`thiserror` generates this
  well), or a struct per situation with a private `kind` plus `is_xxx()` and accessor
  methods. Either way, don't make one crate-wide enum that lists every failure mode in
  the crate, and don't expose details callers cannot act on.
- If a fallible function consumes an argument, return it inside the error so the caller
  can retry without cloning (`FromUtf8Error::into_bytes`).
- Never expose `anyhow::Error` in a library's public API.

**Application error handling:** `anyhow` or `eyre` with `.context("opening config")` is
the right tool. Use one app-level error type, not several. `main` may return
`Result<(), anyhow::Error>`.

**Destructors never fail, panic, or block.** Provide `close(self) -> Result<()>` for
fallible teardown and let `Drop` do best-effort cleanup.

**Document failure modes:** `# Errors` for any `Result`, `# Panics` for any reachable
panic, `# Safety` for every `unsafe fn`.

