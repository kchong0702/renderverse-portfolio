import { useId } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import { relativeDay } from "@/shared/lib/dates";
import type { Job } from "../api/jobs";
import { BAND_TONES, type FitTone } from "../lib/fit";
import PreferenceBreaks from "./PreferenceBreaks";

const FIT_CHIP: Record<FitTone, string> = {
  ok: "bg-ok-bg text-ok",
  warn: "bg-warn-bg text-warn",
  neutral: "bg-chip text-ink-3",
};

interface JobListProps {
  jobs: Job[];
  found: Job[];
  selectedId: string;
  onSelect: (id: string) => void;
}

export default function JobList({
  jobs,
  found,
  selectedId,
  onSelect,
}: JobListProps) {
  const { t, i18n } = useTranslation();
  const foundId = useId();
  const list = "m-0 flex list-none flex-col gap-2 p-0";
  const card = (job: Job) => (
    <li key={job.id}>
      <button
        type="button"
        aria-pressed={job.id === selectedId}
        onClick={() => onSelect(job.id)}
        className={cn(
          "bg-panel text-ink shadow-card flex w-full cursor-pointer items-start gap-3.5 rounded-xl border p-[18px] text-left",
          job.id === selectedId ? "border-amber" : "border-hair",
        )}
      >
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-semibold">{job.title}</span>
          <span className="text-ink-3 text-sm">
            {[job.company, job.location].filter(Boolean).join(" · ")}
          </span>
          {job.posted_at && (
            <span className="text-ink-3 text-sm">
              {t("jobs.posted", {
                when: relativeDay(job.posted_at, i18n.language),
              })}
            </span>
          )}
          <PreferenceBreaks job={job} />
        </span>
        <span
          className={cn(
            "rounded-md px-2 py-0.5 text-[13px] whitespace-nowrap",
            FIT_CHIP[job.analysis ? BAND_TONES[job.analysis.band] : "neutral"],
          )}
        >
          {job.analysis
            ? job.analysis.fit
            : job.status === "found"
              ? t("jobs.notAMatch")
              : t("jobs.notScored")}
        </span>
      </button>
    </li>
  );

  return (
    <div className="flex max-w-[400px] flex-[1_1_300px] flex-col gap-4">
      {jobs.length > 0 && (
        <ul aria-label={t("jobs.postings")} className={list}>
          {jobs.map(card)}
        </ul>
      )}
      {found.length > 0 && (
        <section aria-labelledby={foundId} className="flex flex-col gap-2">
          <h3 id={foundId} className="text-ink-3 m-0 text-sm font-semibold">
            {t("jobs.alsoFound")}
          </h3>
          <ul className={list}>{found.map(card)}</ul>
        </section>
      )}
    </div>
  );
}
