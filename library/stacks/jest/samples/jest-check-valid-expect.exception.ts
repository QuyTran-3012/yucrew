import { expect, test } from '@jest/globals';

const loadOrder = async () => ({
  status: 'ready',
  total: 24,
});

test('loads an order', () => {
  return expect(loadOrder()).resolves.toEqual({
    status: 'ready',
    total: 24,
  });
});
