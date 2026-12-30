export async function retry<T>(operation: () => Promise<T>, delay: number): Promise<T> {
  if (!Number.isFinite(delay) || delay < 0) throw new RangeError('invalid delay');
  try {
    return await operation();
  } catch {
    await new Promise<void>(resolve => setTimeout(resolve, delay));
    return operation();
  }
}
