import React, { createContext, useContext, useEffect, useState } from "react";
import NetInfo from "@react-native-community/netinfo";

// App-wide connectivity state. Mount <ConnectivityProvider> once near the
// root; screens/banner read it via useIsOffline(). Both flags are required:
// isConnected can be true on a captive portal with no real internet.
const Ctx = createContext<boolean>(false);
export const useIsOffline = () => useContext(Ctx);

export function ConnectivityProvider({ children }: { children: React.ReactNode }) {
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    const unsub = NetInfo.addEventListener((s) =>
      setOffline(s.isConnected === false || s.isInternetReachable === false)
    );
    NetInfo.fetch().then((s) =>
      setOffline(s.isConnected === false || s.isInternetReachable === false)
    );
    return unsub;
  }, []);
  return <Ctx.Provider value={offline}>{children}</Ctx.Provider>;
}
