import { useQuery } from "@tanstack/react-query";

import { apiGet } from "../api/client";
import { useTeam } from "../api/queries";
import type { Member } from "../api/types";
import { tr } from "../i18n/tr";
import { href, useHashParam } from "../lib/route";
import { Card } from "../status/Card";
import {
  daysBetween,
  dueTone,
  isOpen,
  localDate,
  quietDays,
  relativeDays,
  shortDate,
  type ProjectCard,
  type ProjectDetail,
  type ProjectEvent,
  type ProjectList,
  type ProjectTask,
} from "./model";

// Under "plan": refreshed after every chat answer / undo (MUTABLE_KEYS).
function useProjects(closed: boolean) {
  return useQuery({
    queryKey: ["plan", "projects", closed],
    queryFn: ({ signal }) => apiGet<ProjectList>(`/projects${closed ? "?closed=true" : ""}`, { signal }),
  });
}

function useProject(id: number) {
  return useQuery({
    queryKey: ["plan", "project", id],
    queryFn: ({ signal }) => apiGet<ProjectDetail>(`/projects/${String(id)}`, { signal }),
  });
}

function useMembers(): (id: string) => Member | undefined {
  const team = useTeam().data;
  const members: Record<string, Member> = Object.fromEntries(
    team ? [team.coordinator, ...team.agents].map((m) => [m.id, m]) : [],
  );
  return (id) => members[id];
}

const TONES = {
  today: "text-rose-700 dark:text-rose-300",
  soon: "text-amber-700 dark:text-amber-300",
  later: "text-slate-600 dark:text-slate-300",
};

/** Projeler: one card per project; a card opens its details (#/projects?id=3). Read only. */
export function ProjectsView() {
  const [idParam, setId] = useHashParam("id");
  const [closedParam, setClosed] = useHashParam("closed");
  const id = idParam ? Number(idParam) : null;
  if (id !== null && Number.isFinite(id)) {
    return (
      <ProjectDetailView
        id={id}
        onBack={() => {
          setId(null);
        }}
      />
    );
  }
  const closed = closedParam === "1";
  return (
    <ProjectGrid
      closed={closed}
      onToggleClosed={() => {
        setClosed(closed ? null : "1");
      }}
    />
  );
}

function ProjectGrid({ closed, onToggleClosed }: { closed: boolean; onToggleClosed: () => void }) {
  const list = useProjects(closed);
  const member = useMembers();
  const data = list.data;
  return (
    <div className="mx-auto flex max-w-[1100px] flex-col gap-4 px-3 py-4 sm:px-6">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="font-grotesk mr-auto text-2xl font-semibold tracking-tight">{tr.projects.title}</h1>
        <label className="flex min-h-9 items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
          <input type="checkbox" checked={closed} onChange={onToggleClosed} />
          {tr.projects.showClosed}
        </label>
      </div>
      <p className="text-sm text-slate-500 dark:text-slate-400">{tr.projects.hint}</p>
      {list.isPending && <p className="text-sm text-slate-500">{tr.projects.loading}</p>}
      {list.isError && (
        <p role="alert" className="text-sm text-rose-600">
          {tr.projects.failed}
        </p>
      )}
      {data?.projects.length === 0 && <p className="text-sm text-slate-500">{tr.projects.empty}</p>}
      {data && data.projects.length > 0 && (
        <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label={tr.projects.title}>
          {data.projects.map((p) => (
            <li key={p.id}>
              <ProjectTile project={p} today={data.today} owner={member(p.owner_id)} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ProjectTile({ project, today, owner }: { project: ProjectCard; today: string; owner: Member | undefined }) {
  const color = owner?.color ?? "#94a3b8";
  const days = project.next_due ? daysBetween(today, project.next_due.date) : null;
  return (
    <a
      href={href("projects", { id: String(project.id) })}
      data-testid="project-card"
      className={`yv-glass yv-rise flex h-full flex-col gap-2 rounded-3xl border-l-4 p-4 transition-transform hover:-translate-y-0.5 ${isOpen(project) ? "" : "opacity-60"}`}
      style={{ borderLeftColor: color }}
    >
      <div className="flex items-start gap-2">
        <h2 className="font-grotesk min-w-0 flex-1 text-lg font-semibold leading-tight tracking-tight">
          {project.name}
        </h2>
        <span className="shrink-0 rounded-full bg-slate-900/5 px-2 py-0.5 text-xs text-slate-600 dark:bg-white/10 dark:text-slate-300">
          {tr.projects.areas[project.area] ?? project.area}
        </span>
      </div>
      <p className="flex items-center gap-1.5 text-sm">
        <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ backgroundColor: color }} aria-hidden />
        <span className="font-medium" style={{ color }}>
          {owner?.name ?? project.owner_id}
        </span>
        {project.status !== "active" && (
          <span className="ml-auto text-xs text-slate-500">{tr.projects.statuses[project.status]}</span>
        )}
      </p>
      {project.next_due && days !== null ? (
        <p className={`text-sm ${TONES[dueTone(days)]}`}>
          <span className="font-medium">{shortDate(project.next_due.date)}</span> ({relativeDays(days)}) ·{" "}
          {project.next_due.title}
        </p>
      ) : (
        <p className="text-sm text-slate-500">{tr.projects.noDue}</p>
      )}
      <p className="mt-auto flex flex-wrap gap-x-3 text-xs text-slate-500 dark:text-slate-400">
        <span>{tr.projects.openTasks(project.open_tasks)}</span>
        {project.open_followups > 0 && <span>{tr.projects.followups(project.open_followups)}</span>}
        {project.stale && (
          <span className="text-amber-700 dark:text-amber-300">
            {tr.projects.quiet(quietDays(today, project.last_activity_at))}
          </span>
        )}
      </p>
    </a>
  );
}

function ProjectDetailView({ id, onBack }: { id: number; onBack: () => void }) {
  const project = useProject(id);
  const member = useMembers();
  const p = project.data;
  const owner = p ? member(p.owner_id) : undefined;
  const color = owner?.color ?? "#94a3b8";
  return (
    <div className="mx-auto flex max-w-[900px] flex-col gap-4 px-3 py-4 sm:px-6">
      <button type="button" onClick={onBack} className="self-start text-sm text-indigo-600 dark:text-[#b3a6ff]">
        {tr.projects.back}
      </button>
      {project.isPending && <p className="text-sm text-slate-500">{tr.projects.loading}</p>}
      {project.isError && (
        <p role="alert" className="text-sm text-rose-600">
          {tr.projects.notFound}
        </p>
      )}
      {p && (
        <>
          <header className="yv-glass rounded-3xl border-l-4 p-4" style={{ borderLeftColor: color }}>
            <h1 className="font-grotesk text-2xl font-semibold tracking-tight">{p.name}</h1>
            <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-slate-600 dark:text-slate-300">
              <span>
                {tr.projects.owner}:{" "}
                <span className="font-medium" style={{ color }}>
                  {owner?.name ?? p.owner_id}
                </span>
              </span>
              <span>{tr.projects.areas[p.area] ?? p.area}</span>
              <span>{tr.projects.statuses[p.status]}</span>
              <span>
                {tr.projects.lastActivity}: {shortDate(localDate(p.last_activity_at))}
              </span>
            </p>
            <p className="mt-2 text-sm">
              {p.next_due ? (
                <>
                  <span className="font-medium">{tr.projects.due}:</span> {shortDate(p.next_due.date)} (
                  {relativeDays(daysBetween(p.today, p.next_due.date))}) · {p.next_due.title}
                </>
              ) : (
                <span className="text-slate-500">{tr.projects.noDue}</span>
              )}
            </p>
            {p.links.length > 0 && (
              <p className="mt-2 flex flex-wrap gap-2 text-sm">
                {p.links.map((link) => (
                  <a
                    key={link.url}
                    href={link.url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="rounded-full bg-indigo-500/10 px-2.5 py-0.5 text-indigo-700 hover:underline dark:text-[#b3a6ff]"
                  >
                    {link.label}
                  </a>
                ))}
              </p>
            )}
          </header>

          <Card title={tr.projects.tasks}>
            <TaskList tasks={p.tasks} empty={tr.projects.noTasks} />
          </Card>
          {p.followups.length > 0 && (
            <Card title={tr.projects.followupList}>
              <ul className="flex flex-col gap-1 text-sm">
                {p.followups.map((f) => (
                  <li key={f.id} className={f.status === "waiting" ? "" : "text-slate-500"}>
                    {f.title} <span className="text-xs text-slate-500">({f.status})</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          <Card title={tr.projects.events}>
            <EventList events={p.events} />
          </Card>
          {p.research.length > 0 && (
            <Card title={tr.projects.research}>
              <ul className="flex flex-col gap-1 text-sm">
                {p.research.map((r) => (
                  <li key={r.id} className="flex gap-2">
                    <span className="w-20 shrink-0 text-xs tabular-nums text-slate-500">{shortDate(localDate(r.created_at))}</span>
                    <a href={href("research", { id: String(r.id) })} className="text-indigo-700 hover:underline dark:text-[#b3a6ff]">
                      {r.title}
                    </a>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          {p.notes && (
            <Card title={tr.projects.notes}>
              <p className="whitespace-pre-line text-sm">{p.notes}</p>
            </Card>
          )}
          {(p.done_tasks.length > 0 || p.past_events.length > 0) && (
            <Card title={tr.projects.doneTasks}>
              <TaskList tasks={p.done_tasks} empty={tr.projects.nothing} done />
              {p.past_events.length > 0 && (
                <>
                  <h3 className="mb-1 mt-3 text-xs font-medium text-slate-500">{tr.projects.pastEvents}</h3>
                  <EventList events={p.past_events} />
                </>
              )}
            </Card>
          )}
        </>
      )}
    </div>
  );
}

function TaskList({ tasks, empty, done = false }: { tasks: ProjectTask[]; empty: string; done?: boolean }) {
  if (tasks.length === 0) return <p className="text-sm text-slate-500">{empty}</p>;
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {tasks.map((t) => (
        <li key={t.id} className={`flex gap-2 ${done ? "text-slate-500 line-through" : ""}`}>
          <span className="w-20 shrink-0 text-xs tabular-nums text-slate-500">
            {t.date ? shortDate(t.date) : tr.projects.weekTask}
          </span>
          {t.title}
        </li>
      ))}
    </ul>
  );
}

function EventList({ events }: { events: ProjectEvent[] }) {
  if (events.length === 0) return <p className="text-sm text-slate-500">{tr.projects.nothing}</p>;
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {events.map((e) => (
        <li key={e.id} className="flex gap-2">
          <span className="w-20 shrink-0 text-xs tabular-nums text-slate-500">
            {shortDate(e.date)}
            {e.time ? ` ${e.time}` : ""}
          </span>
          {e.title}
          {e.location && <span className="text-xs text-slate-500">· {e.location}</span>}
        </li>
      ))}
    </ul>
  );
}
