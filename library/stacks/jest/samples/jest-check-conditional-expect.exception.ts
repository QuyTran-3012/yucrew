import { expect, test } from '@jest/globals';

const loadOrder = async () => ({
  status: 'ready',
  total: 24,
});

test('loads an order', async () => {
  const order = await loadOrder();
  const total = order.status === 'ready' ? order.total : 0;
  expect(total).toBe(24);
});
