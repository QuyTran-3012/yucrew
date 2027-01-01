import type { RepositoryView } from "../studio-client";

type CodeMap = RepositoryView["codeMap"];
const current: CodeMap = {
  state: "ready",
  commit: "1234567890abcdef1234567890abcdef12345678",
  age: 120,
  builtAt: "2026-12-30T03:24:00Z",
  behind: false,
  codeFiles: 86,
  filesLeftOut: 2,
  errorCode: null,
};
export const codeGraphSamples = {
  current,
  none: {
    ...current,
    state: "none",
    commit: null,
    builtAt: null,
    age: null,
    codeFiles: null,
    filesLeftOut: null,
  },
  building: { ...current, state: "building", builtAt: null, age: null, codeFiles: null, filesLeftOut: null },
  behind: { ...current, state: "queued", commit: "abcdef0123456789abcdef0123456789abcdef01", behind: true },
  failed: {
    ...current,
    state: "failed",
    builtAt: null,
    age: null,
    codeFiles: null,
    filesLeftOut: null,
    errorCode: "graph_timeout",
  },
  off: { ...current, state: "off", builtAt: null, age: null, codeFiles: null, filesLeftOut: null },
  small: { ...current, codeFiles: 24, filesLeftOut: 0 },
} satisfies Record<string, CodeMap>;
