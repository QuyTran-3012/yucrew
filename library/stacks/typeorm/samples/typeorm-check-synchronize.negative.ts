// library-expected: no-restricted-syntax
import { DataSource } from "typeorm";

export function createDatabase(url: string): DataSource {
  return new DataSource({
    type: "postgres",
    url,
    synchronize: true,
    migrations: ["dist/migrations/*.js"],
  });
}
