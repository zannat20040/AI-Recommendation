import type { Metadata } from "next";
import { Fraunces, IBM_Plex_Mono, Inter, Outfit, Plus_Jakarta_Sans } from "next/font/google";
import { Toaster } from "sonner";
import { SiteHeader } from "@/components/SiteHeader";
import { RouteGuard } from "@/components/RouteGuard";
import { PermissionsProvider } from "@/lib/permissions-context";
import "./globals.css";

const fraunces = Fraunces({ subsets: ["latin"], variable: "--font-fraunces" });
const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const plexMono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-ibm-plex-mono",
});
// Outfit/Plus Jakarta Sans are used ONLY by the "/" Universities page's new
// design reference -- next/font requires loading at the root, but these are
// deliberately NOT wired into --font-display/--font-sans, so /alumni and
// /universities/[id] keep their existing Fraunces/Inter look unchanged.
const outfit = Outfit({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700", "800"],
  variable: "--font-outfit",
});
const jakarta = Plus_Jakarta_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-jakarta",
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
    <html
      lang="en"
      className={`${fraunces.variable} ${inter.variable} ${plexMono.variable} ${outfit.variable} ${jakarta.variable}`}
    >
      <body>
        <Toaster theme="dark" position="top-right" />
        <PermissionsProvider>
          <SiteHeader />
          <main className="mx-auto max-w-6xl px-6 py-8">
            <RouteGuard>{children}</RouteGuard>
          </main>
        </PermissionsProvider>
      </body>
    </html>
  );
}
