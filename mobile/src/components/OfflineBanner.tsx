import React from "react";
import { Text, View } from "react-native";
import { useIsOffline } from "../lib/connectivity";

// Persistent banner while the device has no usable connection. Rendered
// once in App above the navigator so every screen explains failures.
export function OfflineBanner() {
  const offline = useIsOffline();
  if (!offline) return null;
  return (
    <View
      accessibilityRole="alert"
      style={{ backgroundColor: "#B91C1C", paddingVertical: 8, paddingHorizontal: 16 }}
    >
      <Text style={{ color: "#fff", fontSize: 13, fontWeight: "600", textAlign: "center" }}>
        No internet connection — some screens may be out of date.
      </Text>
    </View>
  );
}
