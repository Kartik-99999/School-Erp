"use client";
import React, { useEffect, useState } from "react";
import api from "@/lib/axios";
import Link from "next/link";
import { useSession } from "next-auth/react";
import { GraduationCap, Book, Calendar, CheckSquare } from "lucide-react";
import { formatDistanceToNow } from "date-fns";

const isPending = (a: any) => a.status !== "Submitted" && a.status !== "Graded";

const toToday = (t: string) => {
  // "09:00 AM" -> today's Date (for active/completed slot status)
  const m = /^(\d{1,2}):(\d{2})\s*([AP]M)$/i.exec((t || "").trim());
  if (!m) return null;
  let h = parseInt(m[1], 10) % 12;
  if (/pm/i.test(m[3])) h += 12;
  const d = new Date();
  d.setHours(h, parseInt(m[2], 10), 0, 0);
  return d;
};

export default function StudentDashboard() {
  const { data: session } = useSession();
  const [profile, setProfile] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [pendingHw, setPendingHw] = useState<any[]>([]);
  const [attendancePct, setAttendancePct] = useState<number | null>(null);
  const [results, setResults] = useState<any[]>([]);
  const [todaySlots, setTodaySlots] = useState<any[]>([]);
  const [notices, setNotices] = useState<any[]>([]);

  useEffect(() => {
    const fetchAll = async () => {
      try {
        const profileRes = await api.get(`/students/me`);
        const prof = profileRes.data?.data;
        setProfile(prof);
        const [hwRes, attRes, resRes, noticesRes] = await Promise.all([
          api.get("/academics/homework/me").catch(() => ({ data: { data: [] } })),
          api.get("/student-portal/attendance").catch(() => ({ data: {} })),
          api.get("/exams/student/me/results").catch(() => ({ data: { data: [] } })),
          api.get("/communication/notices?target=Students").catch(() => ({ data: { data: [] } })),
        ]);
        setPendingHw((hwRes.data?.data || []).filter(isPending));
        setAttendancePct(attRes.data?.summary?.percentage ?? null);
        setResults(resRes.data?.data || []);
        setNotices((noticesRes.data?.data || []).slice(0, 2));
        if (prof?.current_class_id && prof?.current_section_id) {
          try {
            const ttRes = await api.get(
              `/academics/timetable/detailed?class_id=${prof.current_class_id}&section_id=${prof.current_section_id}`
            );
            const days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
            const today = days[new Date().getDay()];
            const slots = (ttRes.data?.data?.schedule?.[today] || []).filter((s: any) => !s.is_break);
            setTodaySlots(slots);
          } catch {
            setTodaySlots([]);
          }
        }
      } catch (err) {
        console.error(err);
      } finally {
        setLoading(false);
      }
    };
    if (session) {
      if ((session.user as any)?.id) {
        fetchAll();
      } else {
        setLoading(false);
      }
    }
  }, [session]);

  const avgScore =
    results.length > 0
      ? Math.round(results.reduce((s, r) => s + (Number(r.percentage) || 0), 0) / results.length)
      : null;
  const now = new Date();
  const slotStatus = (s: any) => {
    const start = toToday(s.start_time);
    const end = toToday(s.end_time);
    if (start && end && now >= start && now <= end) return "active";
    if (end && now > end) return "completed";
    return "upcoming";
  };

  return (
    <div className="max-w-7xl mx-auto space-y-8">
      {/* Welcome Banner */}
      <div className="bg-gradient-to-r from-blue-600 to-indigo-700 rounded-card p-8 sm:p-10 text-white shadow-xl shadow-blue-900/20 relative overflow-hidden">
        <div className="absolute top-0 right-0 w-64 h-64 bg-surface-card/10 rounded-full blur-3xl -mr-20 -mt-20"></div>
        <div className="absolute bottom-0 right-20 w-40 h-40 bg-purple-500/20 rounded-full blur-2xl"></div>
        <div className="relative z-10">
          <h1 className="text-3xl sm:text-4xl font-bold mb-2">
            Welcome back, {profile?.first_name || "Student"}! 👋
          </h1>
          <p className="text-blue-100 text-lg max-w-2xl">
            You have{" "}
            <strong className="text-white">
              {pendingHw.length} pending assignment{pendingHw.length === 1 ? "" : "s"}
            </strong>{" "}
            and {todaySlots.length} class{todaySlots.length === 1 ? "" : "es"} today.
          </p>
        </div>
      </div>

      {loading ? (
        <div className="animate-pulse grid grid-cols-1 md:grid-cols-3 gap-6">
          <div className="bg-surface-card h-40 rounded-card border border-border shadow-sm"></div>
          <div className="bg-surface-card h-40 rounded-card border border-border shadow-sm"></div>
          <div className="bg-surface-card h-40 rounded-card border border-border shadow-sm"></div>
        </div>
      ) : (
        <>
          {/* Stats Row */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
            <div className="bg-surface-card p-6 rounded-card shadow-sm border border-border hover:shadow-md transition-shadow group cursor-pointer flex items-center justify-between">
              <div>
                <p className="text-ink-muted font-medium mb-1">Average Score</p>
                <h3 className="font-bold text-3xl text-ink">
                  {avgScore === null ? "—" : `${avgScore}%`}
                </h3>
                <p className="text-ink-muted text-sm font-medium mt-2 flex items-center gap-1">
                  {results.length === 0 ? "No results published yet" : `Across ${results.length} result${results.length === 1 ? "" : "s"}`}
                </p>
              </div>
              <div className="w-16 h-16 rounded-card bg-purple-50 flex items-center justify-center group-hover:scale-110 transition-transform">
                <GraduationCap className="w-8 h-8 text-purple-600" />
              </div>
            </div>

            <div className="bg-surface-card p-6 rounded-card shadow-sm border border-border hover:shadow-md transition-shadow group cursor-pointer flex items-center justify-between">
              <div>
                <p className="text-ink-muted font-medium mb-1">Attendance</p>
                <h3 className="font-bold text-3xl text-ink">
                  {attendancePct === null ? "—" : `${attendancePct}%`}
                </h3>
                <p className="text-ink-muted text-sm font-medium mt-2 flex items-center gap-1">
                  Target: 85%
                </p>
              </div>
              <div className="w-16 h-16 rounded-card bg-emerald-50 flex items-center justify-center group-hover:scale-110 transition-transform">
                <Calendar className="w-8 h-8 text-emerald-600" />
              </div>
            </div>

            <div className="bg-surface-card p-6 rounded-card shadow-sm border border-border hover:shadow-md transition-shadow group cursor-pointer flex items-center justify-between">
              <div>
                <p className="text-ink-muted font-medium mb-1">Homework</p>
                <h3 className="font-bold text-3xl text-ink">{pendingHw.length}</h3>
                <p className="text-amber-500 text-sm font-medium mt-2 flex items-center gap-1">
                  {pendingHw.length === 0 ? "All caught up" : "Pending"}
                </p>
              </div>
              <div className="w-16 h-16 rounded-card bg-amber-50 flex items-center justify-center group-hover:scale-110 transition-transform">
                <Book className="w-8 h-8 text-amber-600" />
              </div>
            </div>
          </div>

          {/* Grid Content */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
            {/* Today's Schedule */}
            <div className="bg-surface-card rounded-card p-6 sm:p-8 shadow-sm border border-border">
              <div className="flex items-center justify-between mb-6">
                <h3 className="text-xl font-bold text-ink">Today's Schedule</h3>
                <Link
                  href="/student/timetable"
                  className="text-primary-600 text-sm font-semibold hover:underline"
                >
                  View Full
                </Link>
              </div>
              <div className="space-y-6">
                {todaySlots.map((cls: any, idx: number) => {
                  const status = slotStatus(cls);
                  return (
                    <div key={idx} className="flex gap-4 relative">
                      <div className="w-24 text-right shrink-0">
                        <span
                          className={`text-sm font-bold ${status === "active" ? "text-primary-600" : "text-ink-muted"}`}
                        >
                          {cls.start_time}
                        </span>
                      </div>
                      <div className="relative">
                        <div
                          className={`w-3 h-3 rounded-full mt-1.5 ${
                            status === "completed"
                              ? "bg-border"
                              : status === "active"
                                ? "bg-primary-600 ring-4 ring-blue-100"
                                : "bg-surface"
                          }`}
                        ></div>
                        {idx !== todaySlots.length - 1 && (
                          <div className="absolute top-4 bottom-[-1.5rem] left-1.5 w-px bg-surface"></div>
                        )}
                      </div>
                      <div className="pb-6">
                        <h4 className="font-bold text-ink">{cls.subject_name}</h4>
                        {cls.teacher_name && cls.teacher_name !== "-" && (
                          <p className="text-sm text-ink-muted">{cls.teacher_name}</p>
                        )}
                      </div>
                    </div>
                  );
                })}
                {todaySlots.length === 0 && (
                  <p className="text-ink-muted font-medium">No classes scheduled today.</p>
                )}
              </div>
            </div>

            {/* Upcoming Deadlines */}
            <div className="bg-surface-card rounded-card p-6 sm:p-8 shadow-sm border border-border flex flex-col">
              <div className="flex items-center justify-between mb-6">
                <h3 className="text-xl font-bold text-ink">Upcoming Deadlines</h3>
                <Link
                  href="/student/homework"
                  className="text-primary-600 text-sm font-semibold hover:underline"
                >
                  All Tasks
                </Link>
              </div>
              <div className="space-y-4 flex-1">
                {pendingHw.slice(0, 2).map((hw: any) => (
                  <div
                    key={hw.id || hw.title}
                    className="group p-4 rounded-card border border-border hover:border-primary-100 hover:bg-primary-50 transition-colors flex items-start gap-4"
                  >
                    <div className="w-12 h-12 rounded-xl bg-red-100 text-red-600 flex items-center justify-center shrink-0">
                      <Book className="w-6 h-6" />
                    </div>
                    <div>
                      <h4 className="font-bold text-ink group-hover:text-primary-700 transition-colors">
                        {hw.title}
                      </h4>
                      <p className="text-sm text-ink-muted mt-1">{hw.subject}{hw.due ? ` • Due ${hw.due}` : ""}</p>
                    </div>
                  </div>
                ))}
                {pendingHw.length === 0 && (
                  <div className="group p-4 rounded-card border border-border flex items-start gap-4">
                    <div className="w-12 h-12 rounded-xl bg-emerald-100 text-emerald-600 flex items-center justify-center shrink-0">
                      <CheckSquare className="w-6 h-6" />
                    </div>
                    <div>
                      <h4 className="font-bold text-ink">All caught up</h4>
                      <p className="text-sm text-ink-muted mt-1">No pending homework.</p>
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* Recent Notices */}
            <div className="bg-surface-card rounded-card p-6 sm:p-8 shadow-sm border border-border lg:col-span-2">
              <div className="flex items-center justify-between mb-6">
                <h3 className="text-xl font-bold text-ink">Recent Notices & Announcements</h3>
                <a
                  href="/student/notices"
                  className="text-primary-600 text-sm font-semibold hover:underline"
                >
                  Go to Noticeboard
                </a>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {notices.map((n: any) => (
                  <div
                    key={n.id}
                    className="p-5 rounded-card border border-border hover:border-primary-100 hover:shadow-md transition-all flex flex-col gap-3"
                  >
                    <div className="flex items-center gap-2">
                      <span className="px-2.5 py-1 bg-primary-50 text-primary-700 rounded-lg text-xs font-bold uppercase tracking-wider">
                        {n.category || "Notice"}
                      </span>
                      <span className="text-xs text-ink-faint font-medium ml-auto">
                        {n.created_at
                          ? formatDistanceToNow(new Date(n.created_at), { addSuffix: true })
                          : ""}
                      </span>
                    </div>
                    <h4 className="font-bold text-ink">{n.title}</h4>
                    <p className="text-sm text-ink-muted line-clamp-2">{n.body}</p>
                  </div>
                ))}
                {notices.length === 0 && (
                  <p className="text-ink-muted font-medium md:col-span-2">
                    No notices yet. Check back soon.
                  </p>
                )}
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
