import Link from "next/link";

export default function NotFound() {
  return (
    <div className="missing">
      <Link href="/" className="back">
        ‹ Runs
      </Link>
      <h1>Run not found</h1>
      <p className="lede">That run is not on this coordinator.</p>
    </div>
  );
}
