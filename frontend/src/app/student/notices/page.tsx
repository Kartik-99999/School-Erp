"use client";
import React, { useState, useEffect } from "react";
import {
  Megaphone,
  FileText,
  Bell,
  Image as ImageIcon,
  Download,
} from "lucide-react";
import api from "@/lib/axios";
import { formatDistanceToNow } from "date-fns";

export default function StudentFeedPage() {
  const [activeTag, setActiveTag] = useState("All");
  const [feedItems, setFeedItems] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);

  // Backend notice categories today: Notice | Circular. Tags beyond these
  // would always filter to an empty list, so they stay out until the API
  // serves galleries/resources/announcements here.
  const tags = ["All", "Notice", "Circular"];

  useEffect(() => {
    const fetchNotices = async () => {
      try {
        const res = await api.get("/communication/notices?target=Students");
        const notices = res.data.data.map((n: any) => ({
          id: n.id,
          type: n.category || "Notice",
          author: "Admin Department",
          date: formatDistanceToNow(new Date(n.created_at), { addSuffix: true }),
          title: n.title,
          desc: n.body,
          images: [],
          attachments: n.attachment_url
            ? [{ name: "Attachment", url: n.attachment_url }]
            : [],
        }));
        setFeedItems(notices);
      } catch (err) {
        console.error("Failed to load notices", err);
      } finally {
        setLoading(false);
      }
    };
    fetchNotices();
  }, []);

  const filteredFeed =
    activeTag === "All" ? feedItems : feedItems.filter((item) => item.type === activeTag);

  const getTagColor = (type: string) => {
    switch (type) {
      case "Circular":
        return "bg-purple-100 text-purple-700";
      case "Notice":
        return "bg-primary-50 text-primary-700";
      case "Resources":
        return "bg-emerald-100 text-emerald-700";
      case "Announcement":
        return "bg-red-100 text-red-700";
      case "Gallery":
        return "bg-amber-100 text-amber-700";
      default:
        return "bg-surface text-ink";
    }
  };

  const getTagIcon = (type: string) => {
    switch (type) {
      case "Circular":
        return <Megaphone className="w-4 h-4" />;
      case "Notice":
        return <Bell className="w-4 h-4" />;
      case "Resources":
        return <FileText className="w-4 h-4" />;
      case "Announcement":
        return <Megaphone className="w-4 h-4" />;
      case "Gallery":
        return <ImageIcon className="w-4 h-4" />;
      default:
        return null;
    }
  };

  return (
    <div className="max-w-4xl mx-auto space-y-8 pb-12">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h2 className="text-2xl font-bold text-ink">School Feed</h2>
          <p className="text-ink-muted mt-1">Updates, galleries, and resources from your school.</p>
        </div>
      </div>

      {/* Tags Slider */}
      <div className="flex items-center gap-2 overflow-x-auto pb-2 custom-scrollbar">
        {tags.map((tag) => (
          <button
            key={tag}
            onClick={() => setActiveTag(tag)}
            className={`px-5 py-2 rounded-full text-sm font-bold whitespace-nowrap transition-all shadow-sm
              ${
                activeTag === tag
                  ? "bg-slate-800 text-white shadow-md scale-105"
                  : "bg-surface-card text-ink-muted border border-border hover:bg-surface"
              }`}
          >
            {tag}
          </button>
        ))}
      </div>

      {/* Feed Stream */}
      <div className="space-y-6">
        {filteredFeed.map((item) => (
          <div
            key={item.id}
            className="bg-surface-card rounded-card border border-border shadow-sm overflow-hidden animate-in slide-in-from-bottom-4 fade-in duration-500"
          >
            {/* Post Header */}
            <div className="p-6 pb-4 flex items-start justify-between">
              <div className="flex items-center gap-3">
                <div className="w-12 h-12 rounded-full bg-surface flex items-center justify-center text-ink-faint border border-border">
                  <span className="font-bold text-lg text-ink-muted">{item.author[0]}</span>
                </div>
                <div>
                  <h4 className="font-bold text-ink">{item.author}</h4>
                  <p className="text-xs text-ink-muted font-medium">{item.date}</p>
                </div>
              </div>
              <span
                className={`flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold ${getTagColor(item.type)}`}
              >
                {getTagIcon(item.type)} {item.type}
              </span>
            </div>

            {/* Post Content */}
            <div className="px-6 pb-4">
              <h3 className="text-xl font-bold text-ink mb-2">{item.title}</h3>
              <p className="text-ink-muted text-sm leading-relaxed">{item.desc}</p>
            </div>

            {/* Attachments */}
            {item.attachments && item.attachments.length > 0 && (
              <div className="px-6 pb-4">
                {item.attachments.map((att: any, i: number) => (
                  <a
                    key={i}
                    href={att.url}
                    download
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex items-center justify-between p-4 bg-surface border border-border rounded-card hover:bg-surface transition-colors cursor-pointer group"
                  >
                    <div className="flex items-center gap-3">
                      <div className="w-10 h-10 bg-primary-50 text-primary-600 rounded-xl flex items-center justify-center">
                        <FileText className="w-5 h-5" />
                      </div>
                      <div>
                        <p className="text-sm font-bold text-ink group-hover:text-primary-600 transition-colors">
                          {att.name}
                        </p>
                        <p className="text-xs text-ink-muted">Tap to download</p>
                      </div>
                    </div>
                    <Download className="w-5 h-5 text-ink-faint group-hover:text-primary-600" />
                  </a>
                ))}
              </div>
            )}

            {/* Image Gallery Grid */}
            {item.images && item.images.length > 0 && (
              <div
                className={`px-6 pb-4 grid gap-2 ${
                  item.images.length === 1
                    ? "grid-cols-1"
                    : item.images.length === 2
                      ? "grid-cols-2"
                      : "grid-cols-2"
                }`}
              >
                {item.images.map((img: string, i: number) => (
                  <div
                    key={i}
                    className={`relative rounded-card overflow-hidden bg-surface border border-border ${item.images.length === 3 && i === 0 ? "col-span-2 aspect-video" : "aspect-square"}`}
                  >
                    <img
                      src={img}
                      alt="Gallery"
                      className="w-full h-full object-cover hover:scale-105 transition-transform duration-500 cursor-pointer"
                    />
                  </div>
                ))}
              </div>
            )}

          </div>
        ))}
        {filteredFeed.length === 0 && (
          <div className="text-center p-12 bg-surface-card rounded-card border border-border">
            <Megaphone className="w-12 h-12 text-ink-faint mx-auto mb-3" />
            <p className="text-ink-muted font-medium">No posts found for this category.</p>
          </div>
        )}
      </div>
    </div>
  );
}
