## 10. Documentation and comments

- `///` on every public item; `//!` at the top of every public module and the crate root.
  The first sentence is a single line of about fifteen words, because it becomes the
  summary in listings.
- Sections, in this order, as applicable: `# Examples`, `# Errors`, `# Panics`,
  `# Safety`. Examples use `?` with the `fn main` hidden behind `# ` lines, never
  `unwrap()`, because users copy them verbatim. Describe parameters in prose, not a table.
- Document what the signature can't say: preconditions, side effects, ownership
  transfer, complexity, and why. Don't restate the type or the name;
  `/// Removes an element.` on `remove_element` is noise.
- Link items with `` [`Type`] ``. Hide impls users never trigger
  (`From<PrivateError> for PublicError`) with `#[doc(hidden)]`.
- `//` comments explain why, not what: `// SAFETY:`, `// TODO(issue-123):`, non-obvious
  magic values, workarounds with a link. No design journals, "why we chose X" essays, or
  rule-compliance tables in code docs. Document the end state.

