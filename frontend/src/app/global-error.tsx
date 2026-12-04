"use client";

import Link from "next/link";

// Catches errors in the root layout itself (where error.tsx cannot reach).
// Must render its own <html>/<body> since the layout failed.
export default function GlobalErrorPage({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <html lang="en">
      <body className="font-sans antialiased bg-surface text-ink">
        <div className="min-h-screen flex items-center justify-center p-4">
          <div className="bg-surface-card p-8 rounded-card border border-border shadow-xl text-center max-w-lg w-full">
            <h2 className="text-2xl font-bold text-ink mb-2">Something went wrong</h2>
            <p className="text-ink-muted text-sm mb-6">
              The app failed to start. Try reloading
              {error?.digest ? ` (ref ${error.digest})` : ""}.
            </p>
            <div className="flex items-center justify-center gap-3">
              <button
                onClick={() => reset()}
                className="bg-primary-600 text-white px-5 py-2.5 rounded-xl font-bold hover:bg-primary-700 transition-colors"
              >
                Reload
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
      </body>
    </html>
  );
}
