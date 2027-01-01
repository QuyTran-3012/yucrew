import type { RequestView } from "../../studio-client";
type Change = { path: string; body: string; task: number };
const change = (path: string, body: string, task = 0): Change => ({ path, body, task });
export const longPath =
  "src/notes/kiểm-tra-khả-năng-hiển-thị-nội-dung-tiếng-việt-rất-dài-trong-bảng-lịch-sử-phiên-bản-của-yêu-cầu.tsx";
const row = ` import type { Note } from './note';
-import { shortTitle } from './title';
+import { displayTitle } from './title';
@@
 export function NoteRow({ note }: { note: Note }) {
-  return <span className="truncate">{shortTitle(note.title)}</span>;
+  return <span className="break-words" title={note.title}>{displayTitle(note.title)}</span>;
 }`;
const titleTest = ` import { describe, expect, it } from 'vitest';
 import { displayTitle } from '../src/notes/title';
 describe('imported titles', () => {
   it('trims titles', () => expect(displayTitle(' Notes ')).toBe('Notes'));
+  it('preserves long titles', () => expect(displayTitle('Long notebook title')).toBe('Long notebook title'));
+  it('keeps markup as text', () => expect(displayTitle('<img src=x onerror=alert(1)>')).toContain('<img'));
 });`;
const changes: Record<number, Change[]> = {
  71: [
    change("src/notes/note-row.tsx", row),
    change(
      longPath,
      ` export const desktopTitleExamples = [
-  'Work notes',
+  'Ghi chú công việc và kế hoạch rà soát thay đổi với tiêu đề tiếng Việt rất dài',
 ];`,
    ),
    change(
      "tests/note-keyboard.test.ts",
      ` import { expect, it } from 'vitest';
 import { nextSelection } from '../src/notes/selection';
 it('keeps the selected row visible', () => {
-  expect(nextSelection(0, 'ArrowDown', 2)).toBe(0);
+  expect(nextSelection(0, 'ArrowDown', 2)).toBe(1);
+  expect(nextSelection(1, 'ArrowDown', 2)).toBe(1);
 });`,
      1,
    ),
    change(
      "tests/note-rendering.test.ts",
      ` import { expect, it } from 'vitest';
 import { displayTitle } from '../src/notes/title';
 it('keeps the complete Vietnamese title', () => {
-  expect(displayTitle('Ghi chú và kế hoạch dài')).toBe('Ghi chú');
+  expect(displayTitle('Ghi chú và kế hoạch dài')).toBe('Ghi chú và kế hoạch dài');
 });`,
      2,
    ),
  ],
  72: [
    change(
      "src/notes/filter-notes.ts",
      ` import type { Note } from './note';
-import { byTitle } from './sort';
+import { normalizeQuery } from './search-query';
@@
 export function filterNotes(notes: Note[], query: string): Note[] {
-  return notes.filter(note => note.title.includes(query));
+  const needle = normalizeQuery(query);
+  return notes.filter(note => normalizeQuery(note.title + ' ' + note.body).includes(needle));
 }`,
    ),
    change(
      "src/notes/search-query.ts",
      ` export function normalizeQuery(value: string): string {
-  return value;
+  return value.trim().normalize('NFC').toLocaleLowerCase();
 }`,
    ),
    change(
      "tests/note-search.test.ts",
      ` import { expect, it } from 'vitest';
 import { filterNotes } from '../src/notes/filter-notes';
 it('searches note bodies without case sensitivity', () => {
-  expect(filterNotes([{ title: 'Work', body: 'Meeting notes' }], 'MEETING')).toHaveLength(0);
+  expect(filterNotes([{ title: 'Work', body: 'Meeting notes' }], 'MEETING')).toHaveLength(1);
 });`,
    ),
  ],
  73: [
    change(
      "src/sharing/share-link.ts",
      ` import type { Note } from '../notes/note';
-import { findNote } from '../notes/repository';
+import { findScopedNote } from '../notes/repository';
@@
 export function readSharedNote(workspaceId: string, noteId: string): Note | null {
-  return findNote(noteId);
+  return findScopedNote(workspaceId, noteId);
 }`,
    ),
    change(
      "src/notes/repository.ts",
      ` export function findScopedNote(workspaceId: string, noteId: string) {
-  return notes.find(note => note.id === noteId) ?? null;
+  return notes.find(note => note.workspaceId === workspaceId && note.id === noteId) ?? null;
 }`,
    ),
    change(
      "tests/share-links.test.ts",
      ` import { expect, it } from 'vitest';
 import { readSharedNote } from '../src/sharing/share-link';
 it('denies a link from another workspace', () => {
-  expect(readSharedNote('other', 'private-note')).not.toBeNull();
+  expect(readSharedNote('other', 'private-note')).toBeNull();
+  expect(readSharedNote('owner', 'private-note')?.id).toBe('private-note');
 });`,
    ),
  ],
  74: [
    change(
      "src/notes/notebook-menu.tsx",
      ` import { Button } from '../ui/button';
-import { notebooks } from './notebooks';
+import { filterNotebooks } from './notebooks';
@@
 export function NotebookMenu({ query }: { query: string }) {
-  return <div>{notebooks.map(book => <span key={book.id}>{book.name}</span>)}</div>;
+  return <nav aria-label="Notebooks">{filterNotebooks(query).map(book => <Button key={book.id}>{book.name}</Button>)}</nav>;
 }`,
    ),
    change(
      "src/notes/notebooks.ts",
      ` export function filterNotebooks(query: string) {
-  return notebooks;
+  return notebooks.filter(book => book.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
 }`,
    ),
    change(
      "tests/notebook-menu.test.ts",
      ` import { expect, it } from 'vitest';
 import { filterNotebooks } from '../src/notes/notebooks';
 it('keeps an empty query useful', () => {
-  expect(filterNotebooks(' ')).toHaveLength(0);
+  expect(filterNotebooks(' ')).toEqual(notebooks);
+  expect(filterNotebooks('missing notebook')).toEqual([]);
 });`,
    ),
  ],
  75: [
    change("src/notes/note-row.tsx", row),
    change(
      "src/notes/title.ts",
      ` export function displayTitle(title: string): string {
-  return title.trim().slice(0, 24);
+  return title.trim() || 'Untitled note';
 }`,
    ),
    change("tests/note-rendering.test.ts", titleTest),
    change(
      "src/notes/<img src=x onerror=alert(1)>.tsx",
      ` export const importedTitleFixture = {
-  title: 'Note',
+  title: 'An imported note with a long plain-text title',
+  expectedElement: 'span',
 };`,
    ),
  ],
  76: [
    change(
      "src/export/markdown.ts",
      ` import type { Note } from '../notes/note';
-import { escapeHtml } from './html';
+import { escapeHeading } from './markdown-text';
@@
 export function exportMarkdown(note: Note): string {
-  return escapeHtml(note.title + note.body);
+  return '# ' + escapeHeading(note.title) + '\\n\\n' + note.body + '\\n';
 }`,
    ),
    change(
      "src/export/markdown-text.ts",
      ` export function escapeHeading(title: string): string {
-  return title;
+  return title.replaceAll('\\n', ' ').trim();
 }`,
    ),
    change(
      "tests/markdown-export.test.ts",
      ` import { expect, it } from 'vitest';
 import { exportMarkdown } from '../src/export/markdown';
 it('separates the heading from the body', () => {
-  expect(exportMarkdown({ title: 'Work', body: 'Notes' })).toBe('WorkNotes');
+  expect(exportMarkdown({ title: 'Work', body: 'Notes' })).toBe('# Work\\n\\nNotes\\n');
 });`,
    ),
  ],
  77: [
    change(
      "src/drafts/restore-draft.ts",
      ` import type { Draft } from './draft';
-import { addNote } from '../notes/store';
+import { upsertNote } from '../notes/store';
@@
 export function restoreDraft(draft: Draft) {
-  return addNote({ id: draft.noteId, body: draft.body });
+  return upsertNote({ id: draft.noteId, body: draft.body });
 }`,
    ),
    change(
      "src/notes/store.ts",
      ` export function upsertNote(note: Note) {
-  notes.push(note);
+  notes = [...notes.filter(existing => existing.id !== note.id), note];
   return note;
 }`,
    ),
    change(
      "tests/draft-restore.test.ts",
      ` import { expect, it } from 'vitest';
 import { restoreDraft } from '../src/drafts/restore-draft';
 it('restores the same note only once', () => {
   restoreDraft(draft);
+  restoreDraft(draft);
-  expect(notes).toHaveLength(2);
+  expect(notes).toHaveLength(1);
 });`,
    ),
  ],
  78: [
    change(
      "src/notes/note-list.tsx",
      ` import type { Note } from './note';
+import { filterNotes } from './filter-notes';
@@
 export function NoteList({ notes, query }: { notes: Note[]; query: string }) {
-  const visible = notes.filter(note => note.title.includes(query));
+  const visible = filterNotes(notes, query);
   return <ul>{visible.map(note => <li key={note.id}>{note.title}</li>)}</ul>;
 }`,
    ),
    change(
      "src/notes/filter-notes.ts",
      ` export function filterNotes(notes: Note[], query: string): Note[] {
-  throw new Error('Not implemented');
+  return notes.filter(note => note.title.includes(query));
 }`,
    ),
    change(
      "tests/filter-notes.test.ts",
      ` import { expect, it } from 'vitest';
+import { filterNotes } from '../src/notes/filter-notes';
@@
+it('preserves case-sensitive filtering without changing the input', () => {
+  expect(filterNotes(notes, 'Work')).toEqual([notes[0]]);
+  expect(filterNotes(notes, 'work')).toEqual([]);
+  expect(notes).toHaveLength(2);
+});`,
    ),
  ],
  79: [
    change(
      "src/notes/notebook-selection.ts",
      ` import type { Notebook } from './notebook';
-import { firstNotebook } from './notebooks';
+import { readSelectedNotebook } from './preferences';
@@
 export function initialNotebook(notebooks: Notebook[]): string | null {
-  return notebooks[0]?.id ?? null;
+  const selected = readSelectedNotebook();
+  return notebooks.find(book => book.id === selected)?.id ?? notebooks[0]?.id ?? null;
 }`,
    ),
    change(
      "src/notes/preferences.ts",
      ` export function readSelectedNotebook(): string | null {
-  return null;
+  try { return localStorage.getItem('notes.notebook'); } catch { return null; }
 }`,
    ),
    change(
      "tests/notebook-selection.test.ts",
      ` import { expect, it } from 'vitest';
 import { initialNotebook } from '../src/notes/notebook-selection';
 it('ignores a removed notebook', () => {
+  localStorage.setItem('notes.notebook', 'removed');
   expect(initialNotebook(notebooks)).toBe(notebooks[0].id);
 });`,
    ),
  ],
  1: [
    change(
      "src/config/agent-config.ts",
      ` export type AgentConfig = {
-  name: string;
+  name: string;
+  maxAttempts: number;
@@
 export function defaultConfig(): AgentConfig {
-  return { name: 'local' };
+  return { name: 'local', maxAttempts: 1 };
 }`,
    ),
    change(
      "src/config/validate-config.ts",
      ` export function validateConfig(config: AgentConfig): boolean {
-  return Boolean(config.name);
+  return Boolean(config.name.trim()) && Number.isInteger(config.maxAttempts) && config.maxAttempts > 0;
 }`,
    ),
    change(
      "tests/agent-config.test.ts",
      ` import { expect, it } from 'vitest';
 import { defaultConfig } from '../src/config/agent-config';
 it('uses a bounded default', () => {
-  expect(defaultConfig()).toEqual({ name: 'local' });
+  expect(defaultConfig()).toEqual({ name: 'local', maxAttempts: 1 });
 });`,
    ),
  ],
};
function render(files: Change[]): string {
  return files
    .map(({ path, body }) => {
      let delta = 0;
      const hunks = body
        .split("\n@@\n")
        .map((part, index) => {
          const lines = part.split("\n");
          const before = lines.filter((line) => !line.startsWith("+")).length;
          const after = lines.filter((line) => !line.startsWith("-")).length;
          const oldStart = index * 20 + 1;
          const newStart = oldStart + delta;
          delta += after - before;
          return `@@ -${oldStart},${before} +${newStart},${after} @@\n${part}\n`;
        })
        .join("");
      return `diff --git a/${path} b/${path}\n--- a/${path}\n+++ b/${path}\n${hunks}`;
    })
    .join("");
}
export function taskFiles(request: RequestView, index: number): string[] {
  if (request.fixtureCurrentState) return index === 0 ? [...request.fixtureCurrentState.write] : [];
  return (changes[Number(request.data.key.slice(4))] ?? changes[72])
    .filter((file) => file.task === index)
    .map((file) => file.path);
}
export function diffForTask(request: RequestView, taskKey?: string): { files: string[]; text: string } {
  const tasks = request.plans.at(-1)!.data.tasks;
  const slots = new Set(tasks.flatMap((task, index) => (!taskKey || task.key === taskKey ? [index] : [])));
  if (request.fixtureCurrentState) {
    const files = slots.has(0) ? request.fixtureCurrentState.write : [];
    const text = files
      .map((path) => {
        const lines = [
          "# Hiện trạng (mô phỏng)",
          "",
          `## Commit ${request.fixtureCurrentState!.baseSha}`,
          "",
          "## Đề xuất",
          "",
          "Đọc các file nguồn tại commit gốc và dẫn file, dòng trước khi duyệt tài liệu.",
        ];
        return `diff --git a/${path} b/${path}\nnew file mode 100644\n--- /dev/null\n+++ b/${path}\n@@ -0,0 +1,${lines.length} @@\n${lines.map((line) => `+${line}`).join("\n")}\n`;
      })
      .join("");
    return { files: [...files], text };
  }
  const files = (changes[Number(request.data.key.slice(4))] ?? changes[72]).filter((file) =>
    slots.has(file.task),
  );
  return { files: files.map((file) => file.path), text: render(files) };
}
export const diffFiles = changes[75].map((file) => file.path);
export const unifiedDiff = render(changes[75]);
