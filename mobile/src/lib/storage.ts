import { Platform } from "react-native";
import * as SecureStore from "expo-secure-store";

// SecureStore on device; sessionStorage on web (Expo web has no SecureStore,
// and session tokens must not persist in localStorage past the tab — S13).
function webStore(): Storage | null {
  try {
    return typeof sessionStorage !== "undefined" ? sessionStorage : null;
  } catch {
    return null;
  }
}

export async function getItem(key: string): Promise<string | null> {
  if (Platform.OS === "web") {
    try {
      return webStore()?.getItem(key) ?? null;
    } catch {
      return null;
    }
  }
  return SecureStore.getItemAsync(key);
}
export async function setItem(key: string, value: string): Promise<void> {
  if (Platform.OS === "web") {
    try {
      webStore()?.setItem(key, value);
    } catch {}
    return;
  }
  await SecureStore.setItemAsync(key, value);
}
export async function deleteItem(key: string): Promise<void> {
  if (Platform.OS === "web") {
    try {
      webStore()?.removeItem(key);
    } catch {}
    return;
  }
  await SecureStore.deleteItemAsync(key);
}
