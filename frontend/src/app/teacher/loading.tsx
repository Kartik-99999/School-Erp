import { Skeleton, TableSkeleton } from "@/components/ui/Skeleton";

// Segment loading fallback: shown during navigation while the route loads.
export default function Loading() {
  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <div className="space-y-2">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-4 w-96 max-w-full" />
      </div>
      <div className="bg-surface-card rounded-card border border-border overflow-hidden">
        <TableSkeleton rows={6} cols={5} />
      </div>
    </div>
  );
}
