CREATE TABLE "User" (id INTEGER PRIMARY KEY, email TEXT NOT NULL, "passwordHash" TEXT NOT NULL);
INSERT INTO "User" VALUES (1, 'z@example.test', 'hash1'), (2, 'a@example.test', 'hash2'), (3, 'a@example.test', 'hash3');
