## 6. Everyday idioms

- **Iterators over hand loops** when the pipeline is short and reads top-down:
  `values.iter().filter(..).map(..).collect()`, `.any()`, `.sum()`, `.fold()`. Collect
  fallible steps into `Result<Vec<_>, E>` and apply `?`. Keep an explicit `for` loop when
  the body is large, does several jobs, or needs awkward early returns. Bind a long chain
  to a named variable rather than putting it in a `for` header, and prefer `for x in it`
  to `.for_each(|x| ..)`.
- **`Option` / `Result` combinators** (`map`, `and_then`, `ok_or_else`, `unwrap_or_else`,
  `as_ref`, `as_deref`) when they're clearer than `match`, and `match` when they're not.
- **`format!` / `write!`** with inline args (`format!("{name}: {count}")`) for
  concatenation and substitution, not chained `+` or `str::replace`. `write!` into an
  existing buffer in hot paths.
- **Explicit types where inference obscures intent:** on `.into()`, `.parse()`,
  `.collect()`, and complex iterator results. Prefer `let x: Vec<u32> = ..` to a turbofish.
- **Drop guards for cleanup** that must run on early return or unwind. Bind them to a
  name (`let _guard = ..`), because `let _ = ..` drops immediately.
- **Closures that capture mixed ownership:** rebind in a block, then `move`:

  ```rust
  let job = {
      let cfg = cfg.clone();
      move || run(cfg, data)
  };
  ```

- **Import style:** one `use` per module path (`use foo::bar::{Bar, Baz};`); types and
  traits imported and used unqualified (`Regex`); free functions qualified by their module
  (`mem::take`, `fs::read`). Import a trait inside the function that needs it unless the
  whole file uses it. No globs except `use super::*` in tests, `use Enum::*` in a function
  that matches on it, and a framework's prelude such as `use bevy::prelude::*`.
- **Magic numbers** become named `const`s with a doc comment saying where the value
  comes from and what changing it affects.
- **Logging:** structured events through `tracing` or `log`, not `println!` / `dbg!`,
  except for a CLI's own stdout output.

