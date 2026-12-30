export const dynamic = "force-dynamic";
import ConsoleShell from "./console-shell";

export default function ConsoleLayout({ children }: { children: React.ReactNode }) {
  const source = process.env.YUCREW_DATA_SOURCE ?? "fixture";
  if (source !== "fixture" && source !== "api") throw new Error("invalid_data_source");
  return <ConsoleShell source={source}>{children}</ConsoleShell>;
}
