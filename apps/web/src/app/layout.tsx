import type { Metadata } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import { Toaster } from "sonner";

import { ThemeProvider } from "@/components/theme-provider";
import "./globals.css";

export const metadata: Metadata = {
  title: "DataPulse AI Console",
  description: "Detect, investigate and fix data incidents with a human in the loop.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={`${GeistSans.variable} ${GeistMono.variable}`}
    >
      <body className="min-h-screen bg-background font-sans text-body text-foreground">
        <ThemeProvider>
          {children}
          <Toaster position="bottom-right" richColors={false} />
        </ThemeProvider>
      </body>
    </html>
  );
}
