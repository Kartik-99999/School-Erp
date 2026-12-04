import { describe, expect, it } from "vitest";
import { appScheme, linkingConfig, linkingPrefixes, parseNotificationTarget } from "../src/lib/deeplink";

describe("appScheme", () => {
  it("matches the app.config.js formula", () => {
    expect(appScheme("demo")).toBe("erpcoredemo");
    expect(appScheme("Spring-Field 42")).toBe("erpcorespringfield42");
    expect(appScheme("")).toBe("erpcoredemo");
  });

  it("builds prefixes with ://", () => {
    expect(linkingPrefixes("demo")).toEqual(["erpcoredemo://"]);
  });
});

describe("linkingConfig", () => {
  it("maps notice detail with an id param", () => {
    const main: any = (linkingConfig.screens as any).Main;
    expect(main.screens.Notices.screens.NoticeDetail).toBe("notices/:noticeId");
    expect(main.screens.Notices.screens.NoticesList).toBe("notices");
  });

  it("maps id-based detail screens under Home", () => {
    const home: any = (linkingConfig.screens as any).Main.screens.Home.screens;
    expect(home.Receipt).toBe("receipt/:receiptId");
    expect(home.StudentDetail).toBe("student/:studentId");
    expect(home.GalleryDetail).toBe("galleries/:galleryId");
    expect(home.Fees).toBe("fees");
    expect(home.HomeMain).toBe("");
  });
});

describe("parseNotificationTarget", () => {
  it("parses a notice target", () => {
    expect(parseNotificationTarget({ target: "notices/42" })).toEqual({
      path: "notices/42",
      navigate: { tab: "Notices", screen: "NoticeDetail", params: { noticeId: "42" } },
    });
  });

  it("parses the notices list and simple screens", () => {
    expect(parseNotificationTarget({ target: "notices" })?.navigate.screen).toBe("NoticesList");
    expect(parseNotificationTarget({ target: "fees" })).toEqual({
      path: "fees",
      navigate: { tab: "Home", screen: "Fees" },
    });
  });

  it("requires ids for id-based screens", () => {
    expect(parseNotificationTarget({ target: "receipt" })).toBeNull();
    expect(parseNotificationTarget({ target: "receipt/7" })?.navigate).toEqual({
      tab: "Home",
      screen: "Receipt",
      params: { receiptId: "7" },
    });
  });

  it("rejects unknown or missing targets without throwing", () => {
    expect(parseNotificationTarget({})).toBeNull();
    expect(parseNotificationTarget(null)).toBeNull();
    expect(parseNotificationTarget({ target: "admin/drop-tables" })).toBeNull();
    expect(parseNotificationTarget({ target: 42 })).toBeNull();
  });
});
