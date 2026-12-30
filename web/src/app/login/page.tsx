import { redirect } from "next/navigation";
import { LocaleProvider } from "@/lib/i18n/provider";
import { LoginForm } from "@/features/session/login-form";
export const dynamic = "force-dynamic";
export default function LoginPage() {
  const source = process.env.YUCREW_DATA_SOURCE ?? "fixture";
  if (source === "fixture") redirect("/overview");
  if (source !== "api") throw new Error("invalid_data_source");
  return (
    <LocaleProvider>
      <LoginForm />
    </LocaleProvider>
  );
}
