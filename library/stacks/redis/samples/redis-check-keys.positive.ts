import { createClient } from 'redis';

type RedisClient = ReturnType<typeof createClient>;

export async function removeProductCache(client: RedisClient) {
  let removed = 0;
  for await (const keys of client.scanIterator({ MATCH: 'product:*', COUNT: 100 })) {
    if (keys.length > 0) removed += await client.unlink(keys);
  }
  return removed;
}
