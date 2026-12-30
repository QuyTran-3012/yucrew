import { test, expect } from './fixtures';
import { appendFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

test('workspace belongs to this test', async ({ workspace }, testInfo) => {
  await appendFile(process.env.WORKSPACES!, `${testInfo.parallelIndex} ${workspace}\n`);
  await writeFile(join(workspace, 'item.txt'), 'item');
  expect(process.env.RED_SPEC).not.toBe('yes');
});

test('another test has another workspace', async ({ workspace }, testInfo) => {
  await appendFile(process.env.WORKSPACES!, `${testInfo.parallelIndex} ${workspace}\n`);
  await writeFile(join(workspace, 'item.txt'), 'another');
  expect(workspace).toContain('pw-');
});
