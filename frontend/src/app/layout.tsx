import type { Metadata } from "next";
// Fonts are self-hosted from npm (@fontsource-variable/*) instead of next/font/google,
// so the build never fetches from Google Fonts (which broke Vercel builds).
// The --font-* CSS variables these feed are defined in globals.css.
import "@fontsource-variable/plus-jakarta-sans";
import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./globals.css";
import AuthProvider from "@/components/providers/AuthProvider";
import ToastProvider from "@/components/providers/ToastProvider";

export const metadata: Metadata = {
  title: "Erpcore — the operating system for your school",
  description:
    "Admissions, attendance, fees, exams, and communication — one precise grid that runs your entire school. Built for Indian schools.",
};

// Force per-request rendering app-wide (F5): statically prerendered pages
// bake their inline flight scripts at BUILD time, so those scripts can never
// carry the per-request CSP nonce and the browser would block them (dead
// signup form, dead hydration). This ERP is authenticated and dynamic by
// nature — nothing here benefits from static prerendering.
export const dynamic = "force-dynamic";

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="font-sans antialiased bg-surface text-ink">
        <AuthProvider>
          {children}
          <ToastProvider />
        </AuthProvider>
      </body>
    </html>
  );
}
