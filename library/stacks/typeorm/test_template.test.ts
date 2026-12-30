import assert from "node:assert/strict";
import { test } from "node:test";
import { DataSource, QueryFailedError, type QueryRunner } from "typeorm";

// Thay mã dự án.
class Init1700000000000 {
  async up(runner: QueryRunner) {
    await runner.query("CREATE TABLE people (name text CONSTRAINT uq_name UNIQUE)");
  }
}

for (const name of ["Lan", "Mai"]) {
  test(name, async () => {
    const source = new DataSource({type: "postgres", url: process.env.DATABASE_URL,
      migrations: [Init1700000000000]});
    await source.initialize();
    try {
      await source.runMigrations();
      const runner = source.createQueryRunner();
      try {
        await runner.startTransaction();
        assert.deepEqual(await runner.query("TABLE people"), []);
        await runner.query("INSERT INTO people (name) VALUES ($1)", [name]);
        assert.deepEqual(await runner.query("TABLE people"), [{name}]);
        await assert.rejects(runner.query("INSERT INTO people (name) VALUES ($1)", [name]),
          (error) => error instanceof QueryFailedError &&
            error.driverError.code === "23505" && error.driverError.constraint === "uq_name");
      } finally {
        if (runner.isTransactionActive) await runner.rollbackTransaction();
        await runner.release();
      }
    } finally {
      await source.destroy();
    }
  });
}
