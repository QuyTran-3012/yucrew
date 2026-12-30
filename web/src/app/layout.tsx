import type { Metadata } from "next";
import "./globals.css";
export const metadata: Metadata = {
  title: "YuCrew",
  icons: { icon: ["/brand/favicon.ico", "/brand/favicon.svg"], apple: "/brand/apple-touch-icon.png" },
  manifest: "/brand/site.webmanifest",
};
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
