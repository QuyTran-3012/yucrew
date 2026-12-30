// library-expected: jest/valid-expect
import { expect, test } from '@jest/globals';

const loadOrder = async () => ({
  status: 'ready',
  total: 24,
});

test('loads an order', async () => {
  const order = await loadOrder();
  expect(order.status);
  expect(order.total).toBe(24);
});
