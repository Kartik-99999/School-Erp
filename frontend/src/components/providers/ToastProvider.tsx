"use client";
import { Toaster } from "react-hot-toast";

// Mounted once in the root layout: renders toast.success/error/info calls
// from anywhere in the app. Without this, toast() calls are silent no-ops.
export default function ToastProvider() {
  return (
    <Toaster
      position="top-right"
      toastOptions={{
        duration: 4000,
        style: {
          borderRadius: "12px",
          fontSize: "14px",
          fontWeight: 500,
        },
        success: {
          iconTheme: { primary: "#059669", secondary: "#fff" },
        },
        error: {
          iconTheme: { primary: "#dc2626", secondary: "#fff" },
          duration: 5000,
        },
      }}
    />
  );
}
