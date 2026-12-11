import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Cosmochute - AI Assistant",
  description: "Enterprise engineering assistant, approvals, and workflow console.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}



