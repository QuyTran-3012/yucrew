// library-expected: no-restricted-syntax
import { createClient } from 'redis';

type RedisClient = ReturnType<typeof createClient>;

export async function removeProductCache(client: RedisClient) {
  const keys = await client.keys('product:*');
  if (keys.length === 0) return 0;
  return client.unlink(keys);
}
