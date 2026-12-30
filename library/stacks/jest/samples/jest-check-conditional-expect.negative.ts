// library-expected: jest/no-conditional-expect
import { expect, test } from '@jest/globals';

const loadOrder = async () => ({
  status: 'ready',
  total: 24,
});

test('loads an order', async () => {
  const order = await loadOrder();
  if (order.status === 'ready') {
    expect(order.total).toBe(24);
  }
});
