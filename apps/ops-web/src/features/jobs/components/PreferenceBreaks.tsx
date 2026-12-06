import { useTranslation } from "react-i18next";
import Badge from "@/shared/components/Badge";
import type { Job } from "../api/jobs";

export default function PreferenceBreaks({ job }: { job: Job }) {
  const { t, i18n } = useTranslation();
  const { terms } = job;
  if (!terms || job.breaks.length === 0) return null;
  const regions = new Intl.DisplayNames([i18n.language], { type: "region" });

  return (
    <span className="flex flex-wrap gap-1.5">
      {job.breaks.map((preference) => (
        <Badge key={preference} tone="warn">
          {preference === "work_mode"
            ? t(terms.remote ? "jobs.breaks.remote" : "jobs.breaks.onsite")
            : t("jobs.breaks.country", {
                country: terms.country
                  ? (regions.of(terms.country) ?? terms.country)
                  : "",
              })}
        </Badge>
      ))}
    </span>
  );
}
