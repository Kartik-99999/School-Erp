// Pure deep-link helpers: URL scheme, linking config, and push-payload parsing.
// Deliberately free of react-native RUNTIME imports so it stays unit-testable
// under plain vitest (see __tests__/deeplink.test.ts); `import type` is
// erased at compile time. Runtime wiring lives in ./linking.ts.
import type { NavigatorScreenParams } from "@react-navigation/native";
import { SCHOOL_CODE } from "../config";

// Param lists mirror src/navigation/index.tsx exactly. They type both the
// linking config and the navigation ref, so a renamed route fails tsc.
export type HomeParamList = {
  HomeMain: undefined;
  Overview: undefined;
  Timeline: undefined;
  Polls: undefined;
  Galleries: undefined;
  GalleryDetail: { galleryId: string; title?: string };
  LessonPlanner: undefined;
  Appointments: undefined;
  Notifications: undefined;
  Attendance: undefined;
  Fees: undefined;
  PaymentHistory: undefined;
  Ledger: undefined;
  Receipt: { receiptId: string; receiptNumber?: string };
  Timetable: undefined;
  Subjects: undefined;
  Messages: undefined;
  Homework: undefined;
  Exams: undefined;
  ReportCard: undefined;
  Library: undefined;
  Leaves: undefined;
  Payment: undefined;
  Resources: undefined;
  Events: undefined;
  TeacherClasses: undefined;
  MarkAttendance: undefined;
  TeacherSchedule: undefined;
  TeacherHomework: undefined;
  MarksEntry: undefined;
  TeacherRoster: undefined;
  StudentDetail: { studentId: string };
  PostNotice: undefined;
  LeaveApprovals: undefined;
  TeacherLeave: undefined;
  ComingSoon: { title?: string };
};
export type NoticesParamList = {
  NoticesList: undefined;
  NoticeDetail: { noticeId: string } | { notice: object };
};
export type ProfileParamList = {
  ProfileMain: undefined;
  ChangePassword: undefined;
  AcademicYear: undefined;
  ComingSoon: { title?: string };
};
export type MainParamList = {
  Home: NavigatorScreenParams<HomeParamList>;
  Notices: NavigatorScreenParams<NoticesParamList>;
  Profile: NavigatorScreenParams<ProfileParamList>;
};
export type RootParamList = {
  Login: undefined;
  Main: NavigatorScreenParams<MainParamList>;
};

/** App URL scheme. MUST match the formula in app.config.js:
 *  `"erpcore" + schoolCode stripped of non-alphanumerics, lowercased`. */
export function appScheme(schoolCode: string = SCHOOL_CODE): string {
  const safe = schoolCode.replace(/[^a-z0-9]/gi, "").toLowerCase() || "demo";
  return "erpcore" + safe;
}

export function linkingPrefixes(schoolCode: string = SCHOOL_CODE): string[] {
  return [`${appScheme(schoolCode)}://`];
}

// Route names must match src/navigation/index.tsx exactly.
export const linkingConfig = {
  screens: {
    Login: "login",
    Main: {
      screens: {
        Home: {
          screens: {
            HomeMain: "",
            Overview: "overview",
            Timeline: "timeline",
            Polls: "polls",
            Galleries: "galleries",
            GalleryDetail: "galleries/:galleryId",
            LessonPlanner: "lesson-planner",
            Appointments: "appointments",
            Notifications: "notifications",
            Attendance: "attendance",
            Fees: "fees",
            PaymentHistory: "payments",
            Ledger: "ledger",
            Receipt: "receipt/:receiptId",
            Timetable: "timetable",
            Subjects: "subjects",
            Messages: "messages",
            Homework: "homework",
            Exams: "exams",
            ReportCard: "report-card",
            Library: "library",
            Leaves: "leaves",
            Payment: "pay",
            Resources: "resources",
            Events: "events",
            TeacherClasses: "my-classes",
            MarkAttendance: "mark-attendance",
            TeacherSchedule: "my-schedule",
            TeacherHomework: "teacher-homework",
            MarksEntry: "marks-entry",
            TeacherRoster: "roster",
            StudentDetail: "student/:studentId",
            PostNotice: "post-notice",
            LeaveApprovals: "leave-requests",
            TeacherLeave: "apply-leave",
          },
        },
        Notices: {
          screens: {
            NoticesList: "notices",
            NoticeDetail: "notices/:noticeId",
          },
        },
        Profile: {
          screens: {
            ProfileMain: "profile",
            ChangePassword: "profile/password",
            AcademicYear: "profile/year",
          },
        },
      },
    },
  },
};

export interface NotificationTarget {
  /** Deep-link path, e.g. "notices/42" (without scheme prefix). */
  path: string;
  /** Nested navigate args for the root navigator. */
  navigate: { tab: "Home" | "Notices" | "Profile"; screen: string; params?: Record<string, string> };
}

// Push-payload contract (no backend sender exists yet — see notifications.py,
// which only stores tokens; when one is built it must send this shape):
//   { "target": "notices/42" }  or  { "target": "fees" }
// Unknown / missing targets return null and the tap is ignored gracefully.
export function parseNotificationTarget(data: any): NotificationTarget | null {
  const target = typeof data?.target === "string" ? data.target.replace(/^\/+/, "") : "";
  if (!target) return null;
  const [head, id] = target.split("/");
  if (head === "notices" && id) {
    return { path: `notices/${id}`, navigate: { tab: "Notices", screen: "NoticeDetail", params: { noticeId: id } } };
  }
  if (head === "notices") {
    return { path: "notices", navigate: { tab: "Notices", screen: "NoticesList" } };
  }
  const homeScreens: Record<string, { screen: string; param?: string }> = {
    fees: { screen: "Fees" },
    payments: { screen: "PaymentHistory" },
    homework: { screen: "Homework" },
    exams: { screen: "Exams" },
    messages: { screen: "Messages" },
    notifications: { screen: "Notifications" },
    attendance: { screen: "Attendance" },
    leaves: { screen: "Leaves" },
    events: { screen: "Events" },
    "report-card": { screen: "ReportCard" },
    receipt: { screen: "Receipt", param: "receiptId" },
    student: { screen: "StudentDetail", param: "studentId" },
  };
  const entry = homeScreens[head];
  if (!entry) return null;
  if (entry.param) {
    if (!id) return null;
    return { path: `${head}/${id}`, navigate: { tab: "Home", screen: entry.screen, params: { [entry.param]: id } } };
  }
  return { path: head, navigate: { tab: "Home", screen: entry.screen } };
}
