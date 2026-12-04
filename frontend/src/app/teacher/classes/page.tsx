"use client";
import React, { useEffect, useState } from "react";
import Link from "next/link";
import { Users, BookOpen, CalendarDays } from "lucide-react";
import api from "@/lib/axios";
import { useSession } from "next-auth/react";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import toast from "react-hot-toast";

type ClassCard = {
  key: string;
  className: string;
  sectionName: string;
  subjects: string[];
  periodsPerWeek: number;
};

export default function TeacherClassesPage() {
  const { data: session } = useSession();
  const [cards, setCards] = useState<ClassCard[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const fetchClasses = async () => {
      try {
        const meRes = await api.get("/staff/me");
        const me = meRes.data?.data;
        if (!me) {
          setLoading(false);
          return;
        }
        const ttRes = await api.get(`/academics/timetable/teacher/${me.id}`);
        const week: Record<string, any[]> = ttRes.data?.data || {};
        const byClass: Record<string, { subjects: string[]; periods: number }> = {};
        for (const slots of Object.values(week)) {
          for (const s of slots || []) {
            if (s.is_break || s.subject_name === "-") continue;
            const key = `${s.class_name}||${s.section_name}`;
            const entry = byClass[key] || { subjects: [], periods: 0 };
            if (s.subject_name && s.subject_name !== "-" && !entry.subjects.includes(s.subject_name)) {
              entry.subjects.push(s.subject_name);
            }
            entry.periods += 1;
            byClass[key] = entry;
          }
        }
        setCards(
          Object.keys(byClass).map((key) => {
            const v = byClass[key];
            const [className, sectionName] = key.split("||");
            return {
              key,
              className,
              sectionName,
              subjects: v.subjects.sort(),
              periodsPerWeek: v.periods,
            };
          })
        );
      } catch (err: any) {
        console.error(err);
        toast.error(err.response?.data?.detail || "Failed to load classes");
      } finally {
        setLoading(false);
      }
    };
    if ((session?.user as any)?.id) fetchClasses();
    else setLoading(false);
  }, [session]);

  return (
    <div className="max-w-5xl mx-auto space-y-8">
      <PageHeader
        title="My Classes"
        description="Classes on your weekly timetable, derived from your assigned slots."
      />

      {loading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          {[0, 1].map((i) => (
            <div
              key={i}
              className="bg-surface-card p-6 rounded-card shadow-sm border border-border"
            >
              <Skeleton className="h-6 w-40 mb-3" />
              <Skeleton className="h-4 w-64 max-w-full" />
            </div>
          ))}
        </div>
      ) : cards.length === 0 ? (
        <EmptyState
          title="No classes assigned"
          description="You have no timetable slots yet. Once the school office builds the timetable, your classes will appear here."
        />
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          {cards.map((cls) => (
            <div
              key={cls.key}
              className="bg-surface-card p-6 rounded-card shadow-sm border border-border relative group"
            >
              <div className="flex items-start justify-between mb-6">
                <div className="flex items-center gap-4">
                  <div className="w-12 h-12 rounded-xl bg-purple-50 text-purple-600 flex items-center justify-center">
                    <Users className="w-6 h-6" />
                  </div>
                  <div>
                    <h3 className="font-bold text-xl text-ink">
                      {cls.className}
                      {cls.sectionName && cls.sectionName !== "-" ? ` — ${cls.sectionName}` : ""}
                    </h3>
                    <p className="text-sm text-ink-muted">
                      {cls.subjects.length > 0 ? cls.subjects.join(" • ") : "No subjects"}
                    </p>
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-between pt-4 border-t border-border">
                <div>
                  <p className="text-xs font-medium text-ink-muted uppercase tracking-wider mb-1">
                    Periods / week
                  </p>
                  <p className="font-bold text-ink text-lg">{cls.periodsPerWeek}</p>
                </div>
                <div className="text-right">
                  <p className="text-xs font-medium text-ink-muted uppercase tracking-wider mb-1">
                    Subjects
                  </p>
                  <p className="font-bold text-purple-600 text-lg">{cls.subjects.length}</p>
                </div>
              </div>
              <div className="mt-6 flex gap-2">
                <Link
                  href="/teacher/schedule"
                  className="flex-1 px-4 py-2 bg-surface text-ink rounded-xl text-sm font-bold hover:bg-surface transition-colors text-center"
                >
                  <span className="inline-flex items-center gap-2">
                    <CalendarDays className="w-4 h-4" /> View Schedule
                  </span>
                </Link>
                <Link
                  href="/teacher/assignments"
                  className="flex-1 px-4 py-2 bg-purple-600 text-white rounded-xl text-sm font-bold hover:bg-purple-700 transition-colors text-center"
                >
                  <span className="inline-flex items-center gap-2">
                    <BookOpen className="w-4 h-4" /> Assignments
                  </span>
                </Link>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
