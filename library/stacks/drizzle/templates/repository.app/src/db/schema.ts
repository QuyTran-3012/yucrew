import { integer, pgTable, text } from 'drizzle-orm/pg-core';
export const accounts = pgTable('accounts', {
  id: integer('id').primaryKey(),
  name: text('name').notNull(),
  privateNote: text('private_note').notNull(),
});
