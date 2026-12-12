import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ConsultDesk — Knowledge Brain, Inbox Agent & Meeting to Scope",
  description: "3-part Brilliant Directories consulting workspace",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
