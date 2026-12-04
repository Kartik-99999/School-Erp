import React, { useState } from "react";
import { Text, View } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { NavigationContainer } from "@react-navigation/native";
import { StatusBar } from "expo-status-bar";
import { AuthProvider, useAuth } from "./src/auth/AuthContext";
import { ChildProvider } from "./src/child/ChildContext";
import RootNavigator from "./src/navigation";
import { Loader } from "./src/ui";
import { validateLiveConfig } from "./src/config";
import { ConnectivityProvider } from "./src/lib/connectivity";
import { OfflineBanner } from "./src/components/OfflineBanner";
import { linking, navigationRef } from "./src/lib/linking";

function Gate() {
  const { restoring } = useAuth();
  if (restoring) return <Loader />;
  return <RootNavigator />;
}

function ConfigError({ problems }: { problems: string[] }) {
  return (
    <SafeAreaProvider>
      <View style={{ flex: 1, justifyContent: "center", padding: 24, backgroundColor: "#fff" }}>
        <Text style={{ fontSize: 20, fontWeight: "700", marginBottom: 8 }}>
          App is misconfigured
        </Text>
        {problems.map((p) => (
          <Text key={p} style={{ fontSize: 14, color: "#444", marginBottom: 4 }}>
            • {p}
          </Text>
        ))}
        <Text style={{ fontSize: 12, color: "#888", marginTop: 12 }}>
          This build cannot start safely. Rebuild with correct EXPO_PUBLIC_* values.
        </Text>
      </View>
    </SafeAreaProvider>
  );
}

export default function App() {
  // Evaluated once per mount; a broken bundle config fails loudly here
  // instead of producing mysterious per-screen errors.
  const [problems] = useState<string[]>(() => validateLiveConfig());
  if (problems.length > 0) return <ConfigError problems={problems} />;
  return (
    <SafeAreaProvider>
      <StatusBar style="dark" />
      <ConnectivityProvider>
        <OfflineBanner />
        <AuthProvider>
          <ChildProvider>
            <NavigationContainer linking={linking} ref={navigationRef}>
              <Gate />
            </NavigationContainer>
          </ChildProvider>
        </AuthProvider>
      </ConnectivityProvider>
    </SafeAreaProvider>
  );
}
