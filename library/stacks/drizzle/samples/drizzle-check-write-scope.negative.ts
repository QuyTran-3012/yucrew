// library-expected: no-restricted-syntax
import { db } from '../database.ts';
import { sessions } from '../schema.ts';

export async function clearSessions(): Promise<void> {
  await db.delete(sessions);
}

export async function archiveSessions(): Promise<void> {
  await db.update(sessions).set({ archived: true });
}
