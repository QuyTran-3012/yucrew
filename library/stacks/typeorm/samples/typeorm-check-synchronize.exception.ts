import { DataSource } from "typeorm";

export function createDatabase(url: string): DataSource {
  const options = {
    type: "postgres" as const,
    url,
    migrations: ["dist/migrations/*.js"],
  };
  return new DataSource(options);
}
