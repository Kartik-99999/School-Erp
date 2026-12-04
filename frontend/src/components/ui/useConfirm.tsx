"use client";
import React, { useCallback, useState } from "react";
import { ConfirmDialog } from "./ConfirmDialog";

type Pending = {
  title: string;
  description: string;
  confirmText?: string;
  isDestructive?: boolean;
  onConfirm: () => void | Promise<void>;
};

/** Replaces blocking `confirm()` with the branded ConfirmDialog.
 *
 * Usage:
 *   const [confirmDialog, askConfirm] = useConfirm();
 *   const remove = (id: string) =>
 *     askConfirm("Delete item?", "This cannot be undone.", () => void doDelete(id));
 *   // ... render {confirmDialog} once near the root of the returned JSX.
 */
export function useConfirm(): [React.ReactNode, (opts: Pending) => void] {
  const [pending, setPending] = useState<Pending | null>(null);

  const askConfirm = useCallback((opts: Pending) => setPending(opts), []);
  const close = useCallback(() => setPending(null), []);

  const dialog = (
    <ConfirmDialog
      isOpen={pending !== null}
      onClose={close}
      onConfirm={() => {
        // Capture before close clears state (ConfirmDialog also calls onClose).
        const run = pending?.onConfirm;
        setPending(null);
        run?.();
      }}
      title={pending?.title ?? ""}
      description={pending?.description ?? ""}
      confirmText={pending?.confirmText}
      isDestructive={pending?.isDestructive ?? true}
    />
  );
  return [dialog, askConfirm];
}
