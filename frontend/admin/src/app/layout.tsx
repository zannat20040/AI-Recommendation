import type { Metadata } from "next";
import { DM_Sans, JetBrains_Mono, Outfit } from "next/font/google";
import { Toaster } from "sonner";
import { Sidebar } from "@/components/Sidebar";
import { RouteGuard } from "@/components/RouteGuard";
import { BreadcrumbProvider, TopBar } from "@/components/TopBar";
import { PermissionsProvider } from "@/lib/permissions-context";
import "./globals.css";

// DM Sans + JetBrains Mono, reached via --font-display/--font-sans/--font-mono
// in globals.css, are this redesign's real theme -- used by "/", "/login",
// and AccessDenied. Outfit is kept loaded ONLY because several untouched
// pages (alumni, leads, records, settings/user-management, universities/[id],
// StudentProfileModal) reference `var(--font-outfit)` directly via inline
// style, bypassing the token layer entirely -- removing this load doesn't
// error, it just silently drops their heading font to the generic
// sans-serif fallback. Not wired into any --font-* token, same as before
// this pass; touching those pages' own markup is out of scope here.
const dmSans = DM_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700", "800"],
  variable: "--font-dm-sans",
});
const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  variable: "--font-jetbrains-mono",
});
const outfit = Outfit({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700", "800"],
  variable: "--font-outfit",
});

export const metadata: Metadata = {
  title: "ShabujGlobal Admin",
  description: "University data pipeline admin panel",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className={`${dmSans.variable} ${jetbrainsMono.variable} ${outfit.variable}`}>
      <body>
        <Toaster theme="light" position="top-right" />
        <PermissionsProvider>
          <BreadcrumbProvider>
            <div className="flex min-h-screen">
              <Sidebar />
              <main className="min-w-0 flex-1 flex flex-col">
                <TopBar />
                <RouteGuard>{children}</RouteGuard>
              </main>
            </div>
          </BreadcrumbProvider>
        </PermissionsProvider>
      </body>
    </html>
  );
}
