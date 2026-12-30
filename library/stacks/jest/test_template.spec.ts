import { afterEach, expect, jest, test } from '@jest/globals';

// Thay các hàm này bằng import từ ứng dụng.
const countItems = async (items: string[]) => items.length;
const loadItem = async () => {
  throw new Error('unavailable');
};
const clock = { now: () => Date.now() };

afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test('counts the items', async () => {
  await expect(countItems(['apple', 'pear'])).resolves.toBe(2);
});

test('reports an unavailable item', async () => {
  await expect(loadItem()).rejects.toThrow('unavailable');
});

test('reads the clock', () => {
  jest.spyOn(clock, 'now').mockReturnValue(42);
  expect(clock.now()).toBe(42);
});

test('runs the scheduled callback', () => {
  jest.useFakeTimers();
  const callback = jest.fn();
  setTimeout(callback, 100);
  jest.advanceTimersByTime(100);
  expect(callback).toHaveBeenCalledTimes(1);
});
