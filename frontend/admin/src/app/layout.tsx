import type { Metadata } from "next";
import { Fraunces, IBM_Plex_Mono, Inter } from "next/font/google";
import Link from "next/link";
import "./globals.css";

const fraunces = Fraunces({ subsets: ["latin"], variable: "--font-fraunces" });
const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const plexMono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-ibm-plex-mono",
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
      className={`${fraunces.variable} ${inter.variable} ${plexMono.variable}`}
    >
      <body>
        <header className="border-b border-line bg-surface">
          <div className="mx-auto flex max-w-6xl items-baseline gap-3 px-6 py-4">
            <Link href="/" className="font-display text-xl font-semibold text-primary">
              ShabujGlobal{" "}
              {/* brass = the one premium accent: an active underline, nothing more */}
              <span className="border-b-2 border-brass">Admin</span>
            </Link>
            <span className="text-sm text-ink-muted">
              University Recommendation System
            </span>
            <nav className="ml-auto flex gap-4 text-sm">
              <Link href="/" className="text-brand hover:text-primary">
                Universities
              </Link>
              <Link href="/alumni" className="text-brand hover:text-primary">
                Alumni
              </Link>
            </nav>
          </div>
        </header>
        <main className="mx-auto max-w-6xl px-6 py-8">{children}</main>
      </body>
    </html>
  );
}
