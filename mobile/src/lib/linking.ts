// Runtime deep-link wiring for the root NavigationContainer.
import { createNavigationContainerRef, type LinkingOptions } from "@react-navigation/native";
import {
  linkingConfig,
  linkingPrefixes,
  parseNotificationTarget,
  type RootParamList,
} from "./deeplink";

export const navigationRef = createNavigationContainerRef<RootParamList>();

export const linking: LinkingOptions<RootParamList> = {
  prefixes: linkingPrefixes(),
  config: linkingConfig,
};

/** Notification-tap handler: navigates to the payload target when the nav
 * tree is ready and the user is signed in (taps arriving pre-login are
 * dropped — the login gate owns the root stack until a session exists). */
export function handleNotificationTap(data: any, signedIn: boolean): boolean {
  const target = parseNotificationTarget(data);
  if (!target || !signedIn || !navigationRef.isReady()) return false;
  navigationRef.navigate("Main", {
    screen: target.navigate.tab,
    params: { screen: target.navigate.screen, params: target.navigate.params },
  } as never);
  return true;
}
