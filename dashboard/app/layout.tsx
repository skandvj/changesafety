import type { Metadata } from "next";
import Link from "next/link";
import "./style.css";

export const metadata: Metadata = { title: "ChangeSafety" };
export const dynamic = "force-dynamic";

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <div className="nav">
          <div className="nav-inner">
            <Link href="/" className="brand">
              ChangeSafety
            </Link>
            <span className="nav-note">Read-only</span>
          </div>
        </div>
        <main>{children}</main>
      </body>
    </html>
  );
}
