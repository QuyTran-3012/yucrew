import { eq } from 'drizzle-orm';
import { db } from '../database.ts';
import { sessions } from '../schema.ts';

export async function clearSession(sessionId: number): Promise<void> {
  await db.transaction(async (tx) => {
    await tx.delete(sessions).where(eq(sessions.id, sessionId));
    await tx.update(sessions).set({ archived: true }).where(eq(sessions.id, sessionId));
  });
}
