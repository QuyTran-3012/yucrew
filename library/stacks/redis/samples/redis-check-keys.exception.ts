import { createClient } from 'redis';

type RedisClient = ReturnType<typeof createClient>;

export async function saveProfile(client: RedisClient, id: string, profile: Record<string, string>) {
  const fields = Object.keys(profile);
  if (fields.length === 0) return [];
  await client.hSet(`profile:${id}`, profile);
  return fields;
}

export function waitingUsers(queue: Map<string, number>) {
  return [...queue.keys()];
}
