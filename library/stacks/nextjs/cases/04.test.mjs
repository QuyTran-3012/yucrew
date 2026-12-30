// library-expected: team-route
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('team-route', async () => {
  const response = await fetch(process.env.AEGIS_BASE_URL + '/teams/design');
  assert.match(await response.text(), />design</);
});
