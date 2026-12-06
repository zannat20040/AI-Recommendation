// Shared loading-skeleton building blocks + composed per-page skeletons.
// Reuses this app's own tokens only (bg-line for the pulsing fill, the same
// card/border/radius classes each real page already uses) -- no new visual
// language, just a placeholder version of the real shapes. Used from three
// places for the same page: the route's loading.tsx (Suspense fallback),
// RouteGuard's own permission-check loading window, and each page's own
// post-mount data-fetch loading branch -- see RouteGuard.tsx's comment on
// why all three need it, not just loading.tsx alone.

export function SkeletonBlock({ className = "" }: { className?: string }) {
  return <span aria-hidden="true" className={`block animate-pulse rounded-md bg-line ${className}`} />;
}

export function SkeletonPageHeader({ withAction = false }: { withAction?: boolean }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-65 flex flex-col gap-2.5">
        <SkeletonBlock className="h-7 w-56 max-w-full" />
        <SkeletonBlock className="h-3.5 w-90 max-w-full" />
      </div>
      {withAction && <SkeletonBlock className="h-9 w-40 rounded-md shrink-0" />}
    </div>
  );
}

export function SkeletonToolbar({ variant = "tabs" }: { variant?: "tabs" | "search-filters" }) {
  if (variant === "search-filters") {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <SkeletonBlock className="h-9.5 flex-1 min-w-50 rounded-md" />
        <SkeletonBlock className="h-9.5 w-44 rounded-md" />
        <SkeletonBlock className="h-9.5 w-44 rounded-md" />
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-4.5 border-b border-line pb-2.75">
      <SkeletonBlock className="h-4 w-20" />
      <SkeletonBlock className="h-4 w-24" />
      <SkeletonBlock className="h-4 w-20" />
      <SkeletonBlock className="ml-auto h-4 w-40" />
    </div>
  );
}

export function SkeletonStatCards({ count = 4 }: { count?: number }) {
  return (
    <div className="flex flex-wrap gap-3">
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="flex-[1_1_170px] bg-white border border-line rounded-xl py-3.25 px-3.75 flex flex-col gap-2">
          <SkeletonBlock className="h-2.5 w-20" />
          <SkeletonBlock className="h-6 w-14" />
        </div>
      ))}
    </div>
  );
}

// Generic row -- matches the shared shape of BatchRow/RecordRow/leads/staff
// rows (avatar + two text lines + a status pill + N action buttons). No
// `hidden sm:` column here (2026-10 real request, same as the real rows
// this mirrors): every real table now shows every column at every width,
// scrollable instead of narrowed, so its own loading placeholder must not
// quietly show fewer columns than the real row it's about to be replaced
// by -- the caller wraps this in a scrollable, min-width-floored container
// (see SKELETON_LIST_MIN_W below) instead.
export function SkeletonListRow({ showAvatar = true, actionCount = 2 }: { showAvatar?: boolean; actionCount?: number }) {
  return (
    <li className="flex items-center gap-4 py-3.5 px-5 border-b border-[#F2F4F8]">
      {showAvatar && <SkeletonBlock className="h-8 w-8 shrink-0 rounded-full" />}
      <div className="flex-1 min-w-0 flex flex-col gap-1.5">
        <SkeletonBlock className="h-3.5 w-40 max-w-[60%]" />
        <SkeletonBlock className="h-3 w-28 max-w-[45%]" />
      </div>
      <SkeletonBlock className="h-3 w-24 shrink-0" />
      <SkeletonBlock className="h-5 w-20 rounded-full shrink-0" />
      <div className="flex-none flex gap-1.5">
        {Array.from({ length: actionCount }).map((_, i) => (
          <SkeletonBlock key={i} className="h-7.5 w-16 rounded-md" />
        ))}
      </div>
    </li>
  );
}

// Real minimum content width of one SkeletonListRow at a given actionCount
// (avatar 32 + text ~150 + two badges 96+80 + gap-4 x5 80 + px-5 40, plus
// actionCount x (64 + gap)) -- rounded up to a Tailwind spacing step.
// Reused by every composed skeleton below so a card's loading placeholder
// scrolls horizontally instead of overflowing, the same real fix already
// applied to the actual tables these stand in for (2026-10).
const SKELETON_LIST_MIN_W: Record<number, string> = {
  1: "min-w-140",
  2: "min-w-160",
  3: "min-w-200",
};

// Distinct card-row shape used only by the Universities list.
export function SkeletonUniversityRow() {
  return (
    <li className="flex flex-wrap items-center gap-4 rounded-xl border border-line bg-surface px-4.5 py-3.75">
      <SkeletonBlock className="h-9.5 w-9.5 shrink-0 rounded-badge" />
      <div className="min-w-35 flex-[1_1_220px] flex flex-col gap-1.5">
        <SkeletonBlock className="h-4 w-3/5" />
        <SkeletonBlock className="h-3 w-2/5" />
      </div>
      <div className="min-w-35 flex-[1_1_230px]">
        <SkeletonBlock className="h-3 w-4/5" />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <SkeletonBlock className="h-8 w-24 rounded-md" />
        <SkeletonBlock className="h-8 w-20 rounded-md" />
        <SkeletonBlock className="h-8 w-20 rounded-md" />
        <SkeletonBlock className="h-8 w-8 rounded-md" />
      </div>
    </li>
  );
}

export function SkeletonCard({ children, title = true }: { children: React.ReactNode; title?: boolean }) {
  return (
    <div className="bg-white border border-line rounded-xl overflow-hidden">
      {title && (
        <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-col gap-1.5">
          <SkeletonBlock className="h-4 w-40" />
          <SkeletonBlock className="h-3 w-64 max-w-full" />
        </div>
      )}
      {children}
    </div>
  );
}

// Matches a labeled requirement field (label caption + input-height box +
// status caption below), the University detail page's own field shape.
export function SkeletonFormField() {
  return (
    <div className="border border-[#E9EDF5] rounded-badge py-3 px-3.25 bg-surface-subtle flex flex-col gap-2">
      <SkeletonBlock className="h-2.5 w-20" />
      <SkeletonBlock className="h-8 w-full rounded-md" />
      <SkeletonBlock className="h-2.5 w-24" />
    </div>
  );
}

// ── composed, page-level skeletons ──────────────────────────────────────

export function UniversitiesListSkeleton() {
  return (
    <div className="w-full max-w-7xl mx-auto pt-[clamp(20px,3vw,34px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5">
      <SkeletonPageHeader withAction />
      <SkeletonToolbar variant="search-filters" />
      <ul className="flex flex-col gap-3.5">
        {Array.from({ length: 6 }).map((_, i) => (
          <SkeletonUniversityRow key={i} />
        ))}
      </ul>
    </div>
  );
}

export function CoursesPageSkeleton() {
  return (
    <div className="mx-auto flex w-full max-w-[1120px] flex-col gap-5.5 px-[clamp(16px,3vw,32px)] pb-22.5 pt-[clamp(22px,3vw,36px)]">
      <SkeletonPageHeader withAction />
      <SkeletonCard>
        <div className="flex flex-col gap-3 p-5">
          <SkeletonBlock className="h-9 w-full rounded-md" />
          <SkeletonBlock className="h-24 w-full rounded-md" />
        </div>
      </SkeletonCard>
      <SkeletonCard>
        <ul>
          {Array.from({ length: 5 }).map((_, i) => (
            <SkeletonListRow key={i} showAvatar={false} actionCount={1} />
          ))}
        </ul>
      </SkeletonCard>
    </div>
  );
}

export function AlumniPageSkeleton() {
  return (
    <div className="w-full max-w-[1120px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-22.5 flex flex-col gap-5.5">
      <SkeletonPageHeader />
      <SkeletonBlock className="h-22 w-full rounded-xl" />
      <SkeletonToolbar />
      <SkeletonCard>
        <div className="overflow-x-auto">
          <ul className={SKELETON_LIST_MIN_W[3]}>
            {Array.from({ length: 2 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={3} />
            ))}
          </ul>
        </div>
      </SkeletonCard>
      <SkeletonCard>
        <div className="overflow-x-auto">
          <ul className={SKELETON_LIST_MIN_W[2]}>
            {Array.from({ length: 3 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={2} />
            ))}
          </ul>
        </div>
      </SkeletonCard>
    </div>
  );
}

export function RecordsPageSkeleton() {
  return (
    <div className="w-full max-w-280 mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      <SkeletonPageHeader />
      <SkeletonToolbar />
      <SkeletonCard title={false}>
        <div className="overflow-x-auto">
          <ul className={SKELETON_LIST_MIN_W[1]}>
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonListRow key={i} showAvatar={false} actionCount={1} />
            ))}
          </ul>
        </div>
      </SkeletonCard>
    </div>
  );
}

export function LeadsPageSkeleton() {
  return (
    <div className="w-full max-w-280 mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      <SkeletonPageHeader withAction />
      <SkeletonStatCards count={4} />
      <SkeletonToolbar />
      <SkeletonCard title={false}>
        <div className="overflow-x-auto">
          <ul className={SKELETON_LIST_MIN_W[2]}>
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={2} />
            ))}
          </ul>
        </div>
      </SkeletonCard>
    </div>
  );
}

export function UserManagementSkeleton() {
  return (
    <div className="w-full max-w-[1180px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      <SkeletonPageHeader withAction />
      <SkeletonToolbar />
      <SkeletonCard title={false}>
        <div className="overflow-x-auto">
          <ul className={SKELETON_LIST_MIN_W[2]}>
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={2} />
            ))}
          </ul>
        </div>
      </SkeletonCard>
    </div>
  );
}

export function AccessControlSkeleton() {
  return (
    <div className="w-full max-w-[1180px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      <SkeletonPageHeader withAction />
      <div className="flex flex-wrap items-start gap-5">
        <div className="min-w-60 w-full sm:w-70 flex flex-col gap-2">
          {Array.from({ length: 5 }).map((_, i) => (
            <SkeletonBlock key={i} className="h-11 w-full rounded-xl" />
          ))}
        </div>
        <div className="min-w-0 w-full flex-1 sm:min-w-70 sm:w-auto bg-white border border-line rounded-xl p-5 flex flex-col gap-3">
          <SkeletonBlock className="h-4 w-32" />
          {Array.from({ length: 6 }).map((_, i) => (
            <SkeletonBlock key={i} className="h-8 w-full rounded-md" />
          ))}
        </div>
      </div>
    </div>
  );
}

export function UniversityDetailSkeleton() {
  return (
    <div className="w-full max-w-[1080px] mx-auto pt-[clamp(18px,2.5vw,30px)] px-[clamp(16px,3vw,32px)] pb-18 flex flex-col gap-4.5">
      <SkeletonBlock className="h-3.5 w-32" />
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-start gap-3.5">
          <SkeletonBlock className="h-11 w-11 rounded-xl shrink-0" />
          <div className="flex flex-col gap-2">
            <SkeletonBlock className="h-6 w-56 max-w-full" />
            <SkeletonBlock className="h-3 w-40" />
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {Array.from({ length: 5 }).map((_, i) => (
            <SkeletonBlock key={i} className="h-8.5 w-24 rounded-[7px]" />
          ))}
        </div>
      </div>
      <SkeletonCard>
        <div className="py-4.5 px-5 grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
          {Array.from({ length: 8 }).map((_, i) => (
            <SkeletonFormField key={i} />
          ))}
        </div>
      </SkeletonCard>
      <SkeletonCard>
        <div className="py-4.5 px-5 grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <SkeletonBlock key={i} className="h-16 rounded-badge" />
          ))}
        </div>
      </SkeletonCard>
      <SkeletonCard>
        <div className="py-4.5 px-5 flex flex-col gap-2.5">
          {Array.from({ length: 3 }).map((_, i) => (
            <SkeletonBlock key={i} className="h-4 w-full" />
          ))}
        </div>
      </SkeletonCard>
    </div>
  );
}
