/** Projects tab data (GET /api/projects, /api/projects/{id}) and its pure helpers. */

export type ProjectArea = "startup" | "work" | "research" | "event" | "school" | "personal" | "other";
export type ProjectStatus = "active" | "paused" | "done" | "dropped";

export interface ProjectLink {
  label: string;
  url: string;
}

export interface NextDue {
  date: string; // YYYY-MM-DD, local
  title: string;
  source: "project" | "event";
  event_id: number | null;
}

export interface ProjectCard {
  id: number;
  name: string;
  area: ProjectArea;
  owner_id: string;
  status: ProjectStatus;
  next_due: NextDue | null;
  open_tasks: number;
  open_followups: number;
  last_activity_at: string;
  stale: boolean;
  links: ProjectLink[];
}

export interface ProjectList {
  today: string;
  stale_days: number;
  projects: ProjectCard[];
}

export interface ProjectTask {
  id: number;
  title: string;
  status: string;
  date: string | null;
  week_start: string | null;
}

export interface ProjectFollowup {
  id: number;
  title: string;
  status: string;
  next_check_at: string | null;
}

export interface ProjectEvent {
  id: number;
  title: string;
  kind: string;
  date: string;
  time: string | null;
  location: string | null;
}

export interface ProjectDetail extends ProjectCard {
  today: string;
  notes: string | null;
  created_at: string;
  closed_at: string | null;
  tasks: ProjectTask[];
  done_tasks: ProjectTask[];
  followups: ProjectFollowup[];
  events: ProjectEvent[];
  past_events: ProjectEvent[];
  research: { id: number; title: string; created_at: string }[];
}

const DAY_MS = 86_400_000;

/** "2026-12-04" -> [2026, 12, 4] */
function parts(iso: string): [number, number, number] {
  const [y = 1970, m = 1, d = 1] = iso.slice(0, 10).split("-").map(Number);
  return [y, m, d];
}

const utcDay = (iso: string): number => {
  const [y, m, d] = parts(iso);
  return Date.UTC(y, m - 1, d);
};

/** Whole local days from `today` to `date` (both YYYY-MM-DD). */
export function daysBetween(today: string, date: string): number {
  return Math.round((utcDay(date) - utcDay(today)) / DAY_MS);
}

/** How urgent a deliverable is: colours the card's due line. */
export function dueTone(days: number): "today" | "soon" | "later" {
  if (days <= 1) return "today";
  if (days <= 7) return "soon";
  return "later";
}

/** "bugün" / "yarın" / "3 gün sonra" / "5 gün geçti" */
export function relativeDays(days: number): string {
  if (days === 0) return "bugün";
  if (days === 1) return "yarın";
  if (days === -1) return "dün";
  return days > 0 ? `${String(days)} gün sonra` : `${String(-days)} gün geçti`;
}

const MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];

/** "2026-12-04" -> "4 Aralık" */
export function shortDate(iso: string): string {
  const [, m, d] = parts(iso);
  return `${String(d)} ${MONTHS[m - 1] ?? ""}`;
}

/** The browser's local date of an instant: "2026-11-27T21:30:00+00:00" -> "2026-11-28" in Istanbul. */
export function localDate(instant: string): string {
  const at = new Date(instant);
  const pad = (n: number): string => String(n).padStart(2, "0");
  return `${String(at.getFullYear())}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
}

/** Days since the last movement (an instant vs today). */
export function quietDays(today: string, lastActivityAt: string): number {
  return Math.max(0, daysBetween(localDate(lastActivityAt), today));
}

export const isOpen = (p: Pick<ProjectCard, "status">): boolean => p.status === "active" || p.status === "paused";
