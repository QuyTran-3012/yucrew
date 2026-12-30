import { eq } from 'drizzle-orm';
import { db } from '../database.ts';
import { sessions } from '../schema.ts';

export async function removeSession(sessionId: number): Promise<void> {
  await db.delete(sessions).where(eq(sessions.id, sessionId));
}

export async function archiveSession(sessionId: number): Promise<void> {
  await db.update(sessions).set({ archived: true }).where(eq(sessions.id, sessionId));
}
