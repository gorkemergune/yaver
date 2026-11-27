import { useQuery } from "@tanstack/react-query";

import { apiGet } from "../api/client";
import { Markdown } from "../components/Markdown";
import { tr } from "../i18n/tr";
import { href, useHashParam } from "../lib/route";
import { Notice } from "../plan/DayView";
import { localDate, shortDate } from "./model";

interface ResearchNote {
  id: number;
  title: string;
  topic: string;
  created_at: string;
  sources: number;
  project_id: number | null;
  project: string | null;
  content_md: string;
}

/** One research summary (#/research?id=3): Markdown with a source on every claim. */
export function ResearchView() {
  const [id] = useHashParam("id");
  const valid = id !== null && /^\d+$/.test(id);
  const note = useQuery({
    queryKey: ["plan", "research", id],
    queryFn: ({ signal }) => apiGet<ResearchNote>(`/research/${String(id)}`, { signal }),
    enabled: valid,
  });
  if (!valid) return <Notice text={tr.research.notFound} />;
  if (note.isPending) return <Notice text={tr.plan.loading} />;
  if (note.isError) return <Notice text={tr.research.notFound} />;
  const data = note.data;
  const back = data.project_id ? href("projects", { id: String(data.project_id) }) : href("projects");
  return (
    <article className="mx-auto max-w-3xl px-3 py-4 print:max-w-none print:p-0">
      <div className="mb-3 flex items-center gap-2 print:hidden">
        <a href={back} className="rounded-full px-2 py-1.5 text-sm text-slate-600 hover:bg-white/60 dark:text-slate-300 dark:hover:bg-white/10">
          ‹ {data.project ?? tr.projects.title}
        </a>
        <span className="flex-1" />
        <a
          href={`/api/research/${String(data.id)}/download.md`}
          className="rounded-full bg-indigo-500/10 px-3 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-500/20 dark:text-indigo-300"
        >
          {tr.study.downloadMd}
        </a>
      </div>
      <div className="yv-glass yv-rise rounded-3xl p-5 sm:p-7 print:rounded-none print:p-0">
        <header className="mb-4 border-b border-slate-900/10 pb-3 dark:border-white/10">
          <h1 className="font-grotesk text-2xl font-semibold tracking-tight sm:text-3xl">{data.title}</h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            {tr.research.meta(shortDate(localDate(data.created_at)), data.sources)}
          </p>
        </header>
        <div className="study-sheet">
          <Markdown text={data.content_md} />
        </div>
        <p className="mt-6 text-xs text-slate-400 print:hidden">{tr.research.note}</p>
      </div>
    </article>
  );
}
