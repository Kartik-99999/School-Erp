"use client";

import { useEffect } from "react";
import Link from "next/link";

// Root error boundary: catches render/data errors anywhere below the root
// layout. Never renders raw error text (it can contain API internals) —
// the detail goes to the console, the user gets recovery actions.
export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Global Error Caught:", error);
  }, [error]);

  return (
    <div className="min-h-screen flex items-center justify-center bg-surface p-4">
      <div className="bg-surface-card p-8 rounded-card border border-border shadow-xl text-center max-w-lg w-full">
        <h2 className="text-2xl font-bold text-ink mb-2">Something went wrong</h2>
        <p className="text-ink-muted text-sm mb-6">
          We hit an unexpected problem loading this page. Your data is safe —
          try again, or head back home.
          {error?.digest ? ` (ref ${error.digest})` : ""}
        </p>
        <div className="flex items-center justify-center gap-3">
          <button
            onClick={() => reset()}
            className="bg-primary-600 text-white px-5 py-2.5 rounded-xl font-bold hover:bg-primary-700 transition-colors"
          >
            Try again
          </button>
          <Link
            href="/"
            className="px-5 py-2.5 rounded-xl font-bold border border-border text-ink-muted hover:bg-surface transition-colors"
          >
            Go home
          </Link>
        </div>
      </div>
    </div>
  );
}
