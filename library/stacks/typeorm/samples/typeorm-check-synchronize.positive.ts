import { DataSource } from "typeorm";

export function createDatabase(url: string): DataSource {
  return new DataSource({
    type: "postgres",
    url,
    synchronize: false,
    migrations: ["dist/migrations/*.js"],
  });
}
