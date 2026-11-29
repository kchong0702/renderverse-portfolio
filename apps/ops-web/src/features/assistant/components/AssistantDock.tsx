import {
  ArrowUp,
  Check,
  ChevronRight,
  CircleAlert,
  FileCheck,
  FileText,
  LoaderCircle,
  RotateCcw,
  Sparkle,
  X,
  createLucideIcon,
  type LucideIcon,
} from "lucide-react";
import { Fragment, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import type { FieldValue } from "@/features/data/api/data";
import Badge from "@/shared/components/Badge";
import { buttonClass } from "@/shared/components/button";
import { cn } from "@/shared/lib/cn";
import {
  MAX_RECONNECTS,
  sendRefused,
  type Chat,
  type DocumentKind,
  type Outcome,
  type Step,
  type Widget,
} from "../api/assistant";
import {
  useAnswerTask,
  useChangeset,
  useClearConversation,
  useConversation,
  useDecide,
  useDocuments,
  useOlderMessages,
  useSendMessage,
  useSmoothText,
  useStop,
} from "../hooks/useAssistant";
import {
  useAssistantStore,
  type AssistantTurn,
  type ChatEntry,
  type Part,
} from "../state/assistantStore";

const StopSquare = createLucideIcon("StopSquare", [
  [
    "rect",
    {
      x: "5",
      y: "5",
      width: "14",
      height: "14",
      rx: "2",
      fill: "currentColor",
      stroke: "none",
      key: "0",
    },
  ],
]);

const SearchAction = createLucideIcon("SearchAction", [
  ["circle", { cx: "11", cy: "11", r: "7", key: "0" }],
  ["path", { d: "m20 20-3.5-3.5", key: "1" }],
]);

const EditAction = createLucideIcon("EditAction", [
  ["path", { d: "M12 20h9", key: "0" }],
  ["path", { d: "M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z", key: "1" }],
]);

const actionIcons: Partial<Record<string, LucideIcon>> = {
  find_documents: SearchAction,
  find_saved_jobs: SearchAction,
  find_applications: SearchAction,
  find_jobs: SearchAction,
  search_jobs: SearchAction,
  analyse_job: SearchAction,
  search_threads: SearchAction,
  preview_profile_sync: SearchAction,
  update_profile: EditAction,
  edit_document: EditAction,
  assign_career_consultant_task: EditAction,
  copy_for_job: EditAction,
  propose_changeset: EditAction,
  agent: EditAction,
};

const tasks = new Set([
  "assign_career_consultant_task",
  "assign_productivity_assistant_task",
]);

const quietSteps = new Set([
  "choose_document",
  "write_todos",
  "ls",
  "read_file",
  "glob",
  "grep",
]);

function DocumentChoices({
  kind,
  disabled,
  onPick,
}: {
  kind: DocumentKind | null;
  disabled: boolean;
  onPick: (title: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const documents = useDocuments();

  if (documents.isPending)
    return (
      <p role="status" className="text-ink-3 m-0 text-[13px]">
        {t("assistant.documents.loading")}
      </p>
    );
  if (documents.isError)
    return (
      <p role="alert" className="text-crit m-0 text-[13px]">
        {t("assistant.documents.failed", { reason: documents.error.message })}
      </p>
    );

  const choices = documents.data
    .filter((document) => !kind || document.kind === kind)
    .sort(
      (a, b) =>
        Number(b.master) - Number(a.master) ||
        a.title.localeCompare(b.title, i18n.language),
    );
  if (!choices.length)
    return (
      <p className="text-ink-3 m-0 text-[13px]">
        {t("assistant.documents.empty")}
      </p>
    );

  return (
    <div
      role="group"
      aria-label={t(`assistant.documents.groups.${kind ?? "all"}`)}
      className="flex flex-col gap-2"
    >
      {choices.map((document) => (
        <button
          key={document.id}
          type="button"
          disabled={disabled}
          onClick={() => onPick(document.title)}
          className="border-hair bg-panel text-ink flex min-h-12 cursor-pointer items-center gap-2.5 rounded-xl border px-3.5 text-left text-sm disabled:cursor-default disabled:opacity-60"
        >
          <FileText size={16} className="text-ink-3 shrink-0" />
          <span className="flex-1 font-medium">{document.title}</span>
          {document.master ? (
            <Badge tone="accent">{t("assistant.documents.master")}</Badge>
          ) : (
            <span className="text-ink-3 text-xs">
              {t("assistant.documents.edited", {
                date: new Intl.DateTimeFormat(i18n.language, {
                  day: "numeric",
                  month: "short",
                }).format(new Date(document.updated_at)),
              })}
            </span>
          )}
        </button>
      ))}
    </div>
  );
}

function ChatWidget({
  chat,
  taskId,
  widget,
  live,
  answer,
}: {
  chat: Chat;
  taskId: string;
  widget: Widget;
  live: boolean;
  answer: ReturnType<typeof useAnswerTask>;
}) {
  const { t } = useTranslation();
  const typed =
    widget.input_placeholder !== null || widget.choose === "document";

  return (
    <>
      {widget.label && <p className="text-ink m-0 text-sm">{widget.label}</p>}
      {live && widget.input_value !== null && (
        <input
          disabled
          value={widget.input_value}
          aria-label={widget.label ?? undefined}
          className="border-hair bg-ground text-ink min-h-10 rounded-lg border px-3 py-2 text-sm disabled:opacity-60"
        />
      )}
      {live && widget.choose === "document" && (
        <DocumentChoices
          kind={widget.kind}
          disabled={answer.isPending}
          onPick={(title) =>
            answer.mutate({
              chat,
              taskId,
              answer: { input: title },
              shown: title,
            })
          }
        />
      )}
      {live && !typed && (
        <span className="flex gap-2">
          <button
            type="button"
            disabled={answer.isPending}
            onClick={() =>
              answer.mutate({
                chat,
                taskId,
                answer: { accept: true },
                shown: widget.submit_btn ?? t("assistant.send"),
              })
            }
            className={buttonClass("primary")}
          >
            {widget.submit_btn ?? t("assistant.send")}
          </button>
          {widget.cancel_btn !== null && (
            <button
              type="button"
              disabled={answer.isPending}
              onClick={() =>
                answer.mutate({
                  chat,
                  taskId,
                  answer: { accept: false },
                  shown: widget.cancel_btn ?? "",
                })
              }
              className={buttonClass()}
            >
              {widget.cancel_btn}
            </button>
          )}
        </span>
      )}
      {live && answer.error && (
        <p role="alert" className="text-crit m-0 text-[13px]">
          {t("assistant.answerFailed", { reason: answer.error.message })}
        </p>
      )}
    </>
  );
}

type ApprovalState = "pending" | "rejected" | "saving" | "saved" | "unsaved";

function approvalState(entries: ChatEntry[], index: number): ApprovalState {
  const decided = entries[index + 1];
  if (decided?.role !== "user" || !decided.decision) return "pending";
  if (decided.decision === "reject") return "rejected";
  const next = entries[index + 2];
  if (next?.role !== "assistant" || !next.outcome) return "saving";
  return next.parts.some((part) => part.kind === "saved") ? "saved" : "unsaved";
}

function ApprovalCard({
  chat,
  taskId,
  source,
  rows,
  state,
  live,
  decide,
}: {
  chat: Chat;
  taskId: string;
  source: string;
  rows: Extract<Outcome, { status: "profile_approval" }>["rows"];
  state: ApprovalState;
  live: boolean;
  decide: ReturnType<typeof useDecide>;
}) {
  const { t, i18n } = useTranslation();
  const month = (value: string) =>
    value === "present"
      ? t("data.period.now")
      : value.length === 4
        ? value
        : new Intl.DateTimeFormat(i18n.language, {
            month: "short",
            year: "numeric",
          }).format(new Date(`${value}-01T00:00`));
  const show = (field: string, value: FieldValue) =>
    (Array.isArray(value)
      ? field === "highlights"
        ? value.map((line) => `• ${line}`).join("\n")
        : value.join(", ")
      : (field === "start" || field === "end") && value
        ? month(value)
        : value) || t("assistant.approval.empty");
  const decideWith = (approve: boolean) =>
    decide.mutate({ chat, taskId, decision: { approve } });

  return (
    <div
      role="group"
      aria-label={t("assistant.approval.label")}
      className={cn(
        "flex flex-col overflow-hidden rounded-xl border",
        state === "pending" && live ? "border-amber" : "border-hair",
      )}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 px-3.5 py-3">
        <span className="text-sm font-semibold">
          {t("assistant.approval.title")}
        </span>
        {source && (
          <span className="text-ink-3 text-xs">
            {t("assistant.approval.from", { source })}
          </span>
        )}
      </div>
      <div
        className={cn(
          "grid grid-cols-[max-content_minmax(0,1fr)]",
          state === "rejected" && "opacity-[0.55]",
        )}
      >
        {rows.map(({ edit, entry, current }, index) => {
          const key =
            edit.kind === "about" || edit.kind === "entry" ? edit.field : null;
          const field = key
            ? t(`data.review.fields.${key}`)
            : edit.kind === "new_entry"
              ? t(`assistant.approval.newEntry.${edit.entry.kind}`)
              : edit.kind === "new_skill"
                ? t("assistant.approval.skill")
                : t("assistant.approval.link");
          const value =
            edit.kind === "new_entry"
              ? [
                  edit.entry.organisation
                    ? t("data.roleAt", {
                        title: edit.entry.title,
                        organisation: edit.entry.organisation,
                      })
                    : edit.entry.title,
                  edit.entry.start &&
                    (edit.entry.end
                      ? t("data.period.range", {
                          from: month(edit.entry.start),
                          to: month(edit.entry.end),
                        })
                      : month(edit.entry.start)),
                ]
                  .filter(Boolean)
                  .join(" · ")
              : edit.kind === "new_skill"
                ? edit.name
                : edit.kind === "new_link"
                  ? t("assistant.approval.linkValue", {
                      label: edit.label,
                      url: edit.url,
                    })
                  : show(edit.field, edit.value);
          const change =
            (edit.kind === "about" || edit.kind === "entry") &&
            (Array.isArray(current) ? current.length > 0 : Boolean(current));
          return (
            <div
              key={index}
              role="group"
              aria-label={field}
              className="border-hair col-span-2 grid grid-cols-subgrid items-baseline gap-x-4 gap-y-1 border-t px-3.5 py-3 text-sm"
            >
              <p className="col-span-2 m-0 mb-0.5 flex flex-wrap items-baseline gap-x-2">
                <span className="text-ink font-semibold">{field}</span>
                {entry && (
                  <span className="text-ink-3 text-[13px]">{entry}</span>
                )}
              </p>
              {change && (
                <>
                  <span className="text-ink-3 text-[13px]">
                    {t("assistant.approval.current")}
                  </span>
                  <span className="text-ink-3 [overflow-wrap:anywhere] whitespace-pre-wrap">
                    {show(key ?? "", current)}
                  </span>
                </>
              )}
              <span className="text-ink-3 text-[13px]">
                {t(
                  change ? "assistant.approval.new" : "assistant.approval.add",
                )}
              </span>
              <span className="text-ink font-medium [overflow-wrap:anywhere] whitespace-pre-wrap">
                {value}
              </span>
            </div>
          );
        })}
      </div>
      {state === "pending" ? (
        live && (
          <div className="bg-well border-hair flex flex-wrap items-center justify-end gap-x-3 gap-y-2.5 border-t px-3.5 py-3">
            <span className="text-ink-3 mr-auto text-[13px]">
              {t("assistant.approval.note")}
            </span>
            <span className="flex gap-2">
              <button
                type="button"
                disabled={decide.isPending}
                onClick={() => decideWith(false)}
                className={buttonClass()}
              >
                {t("assistant.approval.cancel")}
              </button>
              <button
                type="button"
                disabled={decide.isPending}
                onClick={() => decideWith(true)}
                className={buttonClass("primary")}
              >
                {t("assistant.approval.approve")}
              </button>
            </span>
          </div>
        )
      ) : (
        <div
          role="status"
          className="bg-well border-hair text-ink-2 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t px-3.5 py-3 text-[13px]"
        >
          <span className="flex items-center gap-2">
            {state === "saving" ? (
              <>
                <LoaderCircle size={14} className="animate-spin" />
                {t("assistant.approval.saving")}
              </>
            ) : state === "saved" ? (
              <>
                <Check size={14} strokeWidth={2.4} />
                {t("assistant.approval.saved")}
              </>
            ) : state === "rejected" ? (
              <>
                <X size={14} strokeWidth={2.4} />
                {t("assistant.approval.cancelled")}
              </>
            ) : (
              <>
                <CircleAlert size={14} strokeWidth={2.4} />
                {t("assistant.approval.notSaved")}
              </>
            )}
          </span>
          {state === "saved" && (
            <Link
              to="/data"
              className="text-ink-3 inline-flex items-center gap-0.5 font-semibold underline-offset-2 hover:underline"
            >
              {t("assistant.approval.openData")}
              <ChevronRight size={14} />
            </Link>
          )}
        </div>
      )}
      {live && decide.error && (
        <p role="alert" className="text-crit m-0 px-3.5 py-2 text-[13px]">
          {t("assistant.approval.decideFailed", {
            reason: decide.error.message,
          })}
        </p>
      )}
    </div>
  );
}

type StepPart = Extract<Part, { kind: "step" }>;

type Activity = Extract<Part, { kind: "thinking" | "step" }>;

type Labels = Partial<Record<string, string>>;

function duration({ startedAt, endedAt }: AssistantTurn) {
  if (startedAt === null) return null;
  const seconds = Math.max(
    1,
    Math.round(((endedAt ?? startedAt) - startedAt) / 1000),
  );
  return seconds < 60
    ? `${seconds}s`
    : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

function Timeline({
  id,
  activity,
  done,
  doneSubsteps,
}: {
  id: string;
  activity: Activity[];
  done: Labels;
  doneSubsteps: Partial<Record<string, Labels>>;
}) {
  const { t } = useTranslation();
  const documents = useDocuments();
  const failed: Labels = t("assistant.failedSteps", { returnObjects: true });

  return (
    <ol
      id={id}
      aria-label={t("assistant.whatItDid")}
      className="border-hair text-ink-3 m-0 -mt-1 ml-1.5 flex list-none flex-col gap-2.5 border-l p-0 pl-[15px] text-[13px]"
    >
      {activity.map((part, index) => {
        if (part.kind === "thinking")
          return (
            <li key={index} className="whitespace-pre-wrap">
              {part.text}
            </li>
          );
        const Icon = actionIcons[part.step.name] ?? FileText;
        const label =
          part.step.status === "failed"
            ? (failed[part.step.name] ?? t("assistant.anyFailed"))
            : (done[part.step.name] ?? t("assistant.anyDone"));
        const detail =
          part.step.detail ??
          documents.data?.find(({ id }) => id === part.step.document_id)?.title;
        const substeps = part.substeps.filter(
          (substep) =>
            substep.status === "done" &&
            doneSubsteps[part.step.name]?.[substep.name],
        );
        return (
          <li key={part.step.id} className="flex flex-col gap-1.5">
            <span className="text-ink-2 flex min-w-0 items-center gap-2">
              <span className="text-ink-3 flex shrink-0">
                {part.step.status === "failed" ? (
                  <CircleAlert
                    size={13}
                    strokeWidth={2.4}
                    className="text-crit"
                  />
                ) : (
                  <Icon size={13} strokeWidth={2} />
                )}
              </span>
              <span className="truncate">
                {label}
                {detail && !label.includes(detail) && (
                  <span className="text-ink-3">
                    {` ${t("assistant.stepDetail", { detail })}`}
                  </span>
                )}
              </span>
            </span>
            {substeps.length > 0 && (
              <span className="ml-[21px] flex flex-col gap-1">
                {substeps.map((substep) => (
                  <span key={substep.id}>
                    {doneSubsteps[part.step.name]?.[substep.name]}
                  </span>
                ))}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function Working({
  turn,
  steps,
  substeps,
  done,
  doneSubsteps,
}: {
  turn: AssistantTurn;
  steps: Labels;
  substeps: Partial<Record<string, Labels>>;
  done: Labels;
  doneSubsteps: Partial<Record<string, Labels>>;
}) {
  const { t } = useTranslation();
  const documents = useDocuments();
  const failed: Labels = t("assistant.failedSteps", { returnObjects: true });
  const shown = turn.parts.filter(
    (part): part is StepPart =>
      part.kind === "step" && !quietSteps.has(part.step.name),
  );
  const running = (step: Step) =>
    step.status === "running" || step.status === "waiting";
  const current = shown
    .filter(({ step }) => running(step) && !tasks.has(step.name))
    .at(-1);
  const rows = shown.filter(
    ({ step }) => step.status === "done" || tasks.has(step.name),
  );
  const runningTasks = rows.filter(({ step }) => running(step)).length;
  const currentSubsteps =
    current?.substeps.filter(
      (substep) =>
        (substep.status === "done" &&
          doneSubsteps[current.step.name]?.[substep.name]) ||
        (substep.status === "running" &&
          substeps[current.step.name]?.[substep.name]),
    ) ?? [];
  const thought = turn.parts.filter((part) => part.kind === "thinking").at(-1);
  const thinking = useSmoothText(
    thought?.text ?? "",
    thought === turn.parts.at(-1) && turn.connection.status === "connected",
  );

  return (
    <div className="flex flex-col gap-2.5">
      <p role="status" className="m-0 flex items-center gap-2 text-sm">
        <LoaderCircle
          size={14}
          className={cn(
            "animate-spin",
            turn.connection.status === "connected" ? "text-ink-3" : "text-warn",
          )}
        />
        <span className="shimmer font-medium">
          {turn.connection.status === "retrying"
            ? t("assistant.retrying", { attempt: turn.connection.attempt })
            : turn.connection.status === "reconnecting"
              ? t("assistant.reconnecting", {
                  attempt: turn.connection.attempt,
                  max: MAX_RECONNECTS,
                })
              : current
                ? (steps[current.step.name] ?? t("assistant.anyStep"))
                : runningTasks
                  ? t("assistant.runningTasks", { count: runningTasks })
                  : t("assistant.thinking")}
        </span>
      </p>
      {turn.connection.status === "reconnecting" && (
        <span className="text-ink-3 text-[13px]">
          {t("assistant.keepsRunning")}
        </span>
      )}
      {(rows.length > 0 || currentSubsteps.length > 0) && (
        <div className="border-hair text-ink-3 ml-1.5 flex flex-col gap-[7px] border-l pl-[15px] text-[13px]">
          {rows.map(({ step }) => {
            const label =
              step.status === "failed"
                ? (failed[step.name] ?? t("assistant.anyFailed"))
                : running(step)
                  ? (steps[step.name] ?? t("assistant.anyStep"))
                  : (done[step.name] ?? t("assistant.anyDone"));
            const detail =
              step.detail ??
              documents.data?.find(({ id }) => id === step.document_id)?.title;
            return (
              <span
                key={step.id}
                className={cn(
                  "flex items-center gap-2",
                  running(step) && "text-ink-2",
                )}
              >
                {step.status === "failed" ? (
                  <CircleAlert
                    size={13}
                    strokeWidth={2.4}
                    className="text-crit"
                  />
                ) : running(step) ? (
                  <LoaderCircle
                    size={13}
                    strokeWidth={2.4}
                    className="animate-spin"
                  />
                ) : (
                  <Check size={13} strokeWidth={2.4} className="text-ok" />
                )}
                {label}
                {detail &&
                  !label.includes(detail) &&
                  ` ${t("assistant.stepDetail", { detail })}`}
              </span>
            );
          })}
          {current &&
            currentSubsteps.map((substep) =>
              substep.status === "done" ? (
                <span key={substep.id} className="flex items-center gap-2">
                  <Check size={13} strokeWidth={2.4} className="text-ok" />
                  {doneSubsteps[current.step.name]?.[substep.name]}
                </span>
              ) : (
                <span
                  key={substep.id}
                  className="text-ink-2 flex items-center gap-2"
                >
                  <LoaderCircle
                    size={13}
                    strokeWidth={2.4}
                    className="animate-spin"
                  />
                  {substeps[current.step.name]?.[substep.name]}
                </span>
              ),
            )}
        </div>
      )}
      {thought && (
        <p className="text-ink-3 m-0 mt-0.5 line-clamp-2 text-[13px] italic">
          {thinking.trim()}
        </p>
      )}
    </div>
  );
}

function ProposedEdits({
  documentId,
  changesetId,
}: {
  documentId: string;
  changesetId: string;
}) {
  const { t } = useTranslation();
  const documents = useDocuments();
  const changeset = useChangeset(documentId, changesetId).data?.changeset;
  const decided = changeset && changeset.status !== "pending";

  return (
    <div
      className={cn(
        "border-hair bg-well flex items-center gap-2.5 rounded-xl border px-3 py-2.5",
        decided && "opacity-[0.55]",
      )}
    >
      <FileCheck size={16} className="text-amber shrink-0" />
      <span className="flex flex-1 flex-col leading-tight">
        <span className="text-ink text-sm font-semibold">
          {changeset?.status === "pending"
            ? t("assistant.editsToReview", { count: changeset.edits.length })
            : changeset?.status === "accepted"
              ? t("assistant.editsAccepted")
              : changeset?.status === "rejected"
                ? t("assistant.editsRejected")
                : t("assistant.proposedEdits")}
        </span>
        <span className="text-ink-3 text-xs">
          {documents.data?.find(({ id }) => id === documentId)?.title}
        </span>
      </span>
      {!decided && (
        <Link
          to={`/documents?doc=${documentId}&panel=changes`}
          className="bg-primary text-on-primary flex min-h-9 items-center rounded-full px-3.5 text-[13px] font-semibold no-underline"
        >
          {t("assistant.review")}
        </Link>
      )}
    </div>
  );
}

function Reply({ text, streaming }: { text: string; streaming: boolean }) {
  return (
    <p className="text-ink m-0 text-sm whitespace-pre-wrap">
      {useSmoothText(text, streaming)}
    </p>
  );
}

function Turn({
  chat,
  turn,
  last,
  answer,
  decide,
  approval,
  onRetry,
}: {
  chat: Chat;
  turn: AssistantTurn;
  last: boolean;
  answer: ReturnType<typeof useAnswerTask>;
  decide: ReturnType<typeof useDecide>;
  approval: ApprovalState;
  onRetry?: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const took = duration(turn);
  const steps: Labels = t("assistant.steps", { returnObjects: true });
  const substeps: Partial<Record<string, Labels>> = t("assistant.substeps", {
    returnObjects: true,
  });
  const done: Labels = t("assistant.done", { returnObjects: true });
  const doneSubsteps: Partial<Record<string, Labels>> = t(
    "assistant.doneSubsteps",
    { returnObjects: true },
  );
  const running = turn.outcome === null;
  const proposed = turn.parts
    .filter((part) => part.kind === "proposed")
    .sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt));
  const activity = turn.parts.filter(
    (part): part is Activity =>
      (part.kind === "thinking" && Boolean(part.text.trim())) ||
      (part.kind === "step" &&
        (part.step.status === "done" ||
          (part.step.status === "failed" && tasks.has(part.step.name))) &&
        !quietSteps.has(part.step.name)),
  );
  const timelineId = useId();

  return (
    <div className="flex flex-col gap-3.5">
      {running ? (
        <Working
          turn={turn}
          steps={steps}
          substeps={substeps}
          done={done}
          doneSubsteps={doneSubsteps}
        />
      ) : (
        activity.length > 0 && (
          <>
            <button
              type="button"
              aria-expanded={open}
              aria-controls={timelineId}
              onClick={() => setOpen(!open)}
              className="text-ink-3 flex cursor-pointer items-center gap-1.5 self-start border-0 bg-transparent px-0 py-1 text-[13px] font-medium"
            >
              {took
                ? t("assistant.thoughtFor", { duration: took })
                : t("assistant.whatItDid")}
              <ChevronRight
                size={14}
                strokeWidth={2}
                className={
                  open
                    ? "rotate-90 transition-transform"
                    : "transition-transform"
                }
              />
            </button>
            {open && (
              <Timeline
                id={timelineId}
                activity={activity}
                done={done}
                doneSubsteps={doneSubsteps}
              />
            )}
          </>
        )
      )}
      {turn.parts.map(
        (part, index) =>
          part.kind === "text" && (
            <Reply
              key={index}
              text={part.text}
              streaming={
                running &&
                index === turn.parts.length - 1 &&
                turn.connection.status === "connected"
              }
            />
          ),
      )}
      {proposed.map((part) => (
        <ProposedEdits
          key={part.changesetId}
          documentId={part.documentId}
          changesetId={part.changesetId}
        />
      ))}
      {turn.outcome?.status === "input_required" ? (
        <ChatWidget
          chat={chat}
          taskId={turn.outcome.task_id}
          widget={turn.outcome.widget}
          live={last}
          answer={answer}
        />
      ) : turn.outcome?.status === "profile_approval" ? (
        <ApprovalCard
          chat={chat}
          taskId={turn.outcome.task_id}
          source={turn.outcome.source}
          rows={turn.outcome.rows}
          state={approval}
          live={last}
          decide={decide}
        />
      ) : turn.outcome?.status === "failed" ? (
        <div
          role="alert"
          className="bg-crit-bg flex items-start gap-2.5 rounded-xl px-3 py-2.5"
        >
          <CircleAlert
            size={15}
            strokeWidth={2}
            className="text-crit mt-0.5 shrink-0"
          />
          <span className="flex flex-1 flex-col gap-2">
            <span className="text-ink text-[13px]">{turn.outcome.reason}</span>
            {onRetry && (
              <button
                type="button"
                onClick={onRetry}
                className="text-ink-3 min-h-8 cursor-pointer self-start rounded-full border-0 bg-transparent px-3 text-[13px] font-medium"
              >
                {t("assistant.tryAgain")}
              </button>
            )}
          </span>
        </div>
      ) : (
        turn.outcome?.status === "cancelled" && (
          <span className="border-hair text-ink-3 flex items-center gap-1.5 self-start rounded-full border px-2.5 py-0.5 text-xs font-medium">
            <StopSquare size={10} />
            {t("assistant.youStopped")}
          </span>
        )
      )}
    </div>
  );
}

export default function AssistantDock({
  topic,
  suggestions,
}: {
  topic?: string;
  suggestions: { label: string; text: string }[];
}) {
  const { t, i18n } = useTranslation();
  const open = useAssistantStore((state) => state.open);
  const setOpen = useAssistantStore((state) => state.setOpen);
  const document = useAssistantStore((state) => state.document);
  const { chat, entries, running, history, error } = useConversation({
    agent: "career-director",
  });
  const older = useOlderMessages(history);
  const clear = useClearConversation();
  const documentKind = useDocuments().data?.find(
    ({ id }) => id === document?.id,
  )?.kind;
  const send = useSendMessage();
  const answer = useAnswerTask();
  const decide = useDecide();
  const stop = useStop();
  const current = entries.at(-1);
  const asked = entries.at(-2);
  const retryable =
    asked?.role === "user" && !asked.answered ? asked : undefined;
  const outcome = current?.role === "assistant" ? current.outcome : null;
  const asking =
    outcome?.status === "input_required" &&
    (outcome.widget.input_placeholder !== null ||
      outcome.widget.choose === "document")
      ? outcome
      : undefined;
  const approving =
    outcome?.status === "profile_approval" ? outcome : undefined;
  const [draft, setDraft] = useState("");
  const toggleRef = useRef<HTMLButtonElement>(null);
  const transcriptRef = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  const panelId = useId();
  const empty = entries.length === 0;
  const placeholder = asking
    ? (asking.widget.input_placeholder ?? t("assistant.documents.typeTitle"))
    : approving
      ? t("assistant.approval.placeholder")
      : document
        ? t(`assistant.placeholders.${documentKind ?? "document"}`)
        : empty
          ? t("assistant.placeholder")
          : t("assistant.followUp");

  useEffect(() => {
    if (pinned.current)
      transcriptRef.current?.scrollTo({
        top: transcriptRef.current.scrollHeight,
      });
  }, [entries, open]);

  const close = () => {
    setOpen(false);
    toggleRef.current?.focus();
  };

  const submit = (text: string) => {
    if (
      !text.trim() ||
      !chat ||
      !history.isSuccess ||
      running ||
      answer.isPending ||
      decide.isPending
    )
      return;
    pinned.current = true;
    if (approving)
      decide.mutate({
        chat,
        taskId: approving.task_id,
        decision: { approve: false, message: text.trim() },
      });
    else if (asking)
      answer.mutate({
        chat,
        taskId: asking.task_id,
        answer: { input: text.trim(), accept: true },
        shown: text.trim(),
      });
    else
      send.mutate(
        { chat, text: text.trim() },
        { onError: (error) => sendRefused(error) && setDraft(text) },
      );
    setDraft("");
  };

  return (
    <div
      onKeyDown={(event) => open && event.key === "Escape" && close()}
      className="fixed right-7 bottom-7 z-30 flex flex-col items-end gap-3"
    >
      {open && (
        <section
          id={panelId}
          aria-label={t("assistant.title")}
          className={cn(
            "bg-panel border-hair shadow-float flex w-[360px] max-w-[calc(100vw-56px)] flex-col rounded-2xl border",
            !empty && "h-[min(720px,calc(100vh-136px))] overflow-hidden",
          )}
        >
          {empty ? (
            <div className="border-hair-soft flex flex-col gap-0.5 border-b px-[18px] py-4">
              <span className="flex items-center gap-2 font-semibold">
                <span className="text-amber flex">
                  <Sparkle size={16} />
                </span>
                {t("assistant.title")}
              </span>
              <span className="text-ink-3 text-[13px]">
                {document
                  ? t("assistant.aboutDocument", { title: document.title })
                  : topic
                    ? t("assistant.askAbout", {
                        topic: topic.toLocaleLowerCase(i18n.language),
                      })
                    : t("assistant.askAnything")}
              </span>
            </div>
          ) : (
            <header className="border-hair-soft flex items-center gap-2 border-b px-4 py-3.5">
              <span className="text-amber flex">
                <Sparkle size={16} />
              </span>
              <span className="flex-1 font-semibold">
                {t("assistant.title")}
              </span>
              <span className="text-ink-3 text-xs">
                {document?.title ?? topic}
              </span>
              <button
                type="button"
                aria-label={t("assistant.clear")}
                title={t("assistant.clear")}
                disabled={clear.isPending || running !== undefined}
                onClick={() =>
                  window.confirm(t("assistant.confirmClear")) &&
                  clear.mutate({ agent: "career-director" })
                }
                className="text-ink-3 flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full border-0 bg-transparent disabled:cursor-default disabled:opacity-40"
              >
                <RotateCcw size={15} />
              </button>
            </header>
          )}
          {(error || clear.error) && (
            <p
              role="alert"
              className="text-crit border-hair-soft m-0 border-b px-4 py-3 text-[13px]"
            >
              {error
                ? t("assistant.historyFailed", { reason: error.message })
                : clear.error &&
                  t("assistant.clearFailed", { reason: clear.error.message })}
            </p>
          )}
          {empty ? (
            <div className="flex flex-col gap-2 px-[18px] py-4">
              {(document
                ? t("assistant.documentSuggestions", {
                    returnObjects: true,
                  }).map((text) => ({ label: text, text }))
                : suggestions
              ).map(({ label, text }) => (
                <button
                  key={label}
                  type="button"
                  onClick={() => submit(text)}
                  className="border-hair text-ink-2 min-h-9 cursor-pointer rounded-[10px] border bg-transparent px-3 py-2 text-left text-[13px]"
                >
                  {label}
                </button>
              ))}
            </div>
          ) : (
            <ol
              ref={transcriptRef}
              aria-label={t("assistant.conversation")}
              aria-live="polite"
              aria-busy={running !== undefined}
              onScroll={(event) => {
                const { scrollHeight, scrollTop, clientHeight } =
                  event.currentTarget;
                pinned.current = scrollHeight - scrollTop - clientHeight < 32;
              }}
              className="m-0 flex min-h-0 flex-1 list-none flex-col gap-3.5 overflow-y-auto px-4 py-[18px]"
            >
              {history.hasNextPage && (
                <li
                  ref={older}
                  role="status"
                  className="text-ink-3 min-h-px text-center text-[13px]"
                >
                  {history.isFetchingNextPage && t("assistant.loadingOlder")}
                </li>
              )}
              {chat &&
                entries.map((entry, index) =>
                  entry.role === "user" &&
                  entry.decision &&
                  !entry.text ? null : (
                    <Fragment key={entry.id}>
                      {entry.role === "user" &&
                        index > 0 &&
                        !entry.answered && (
                          <li
                            role="presentation"
                            className="bg-hair-soft my-1 h-px shrink-0"
                          />
                        )}
                      <li className="flex flex-col">
                        {entry.role === "user" ? (
                          <p className="bg-bubble text-ink m-0 max-w-[85%] self-end rounded-2xl rounded-br-[4px] px-[13px] py-[9px] text-sm whitespace-pre-wrap">
                            {entry.text}
                          </p>
                        ) : (
                          <Turn
                            chat={chat}
                            turn={entry}
                            last={entry === current}
                            answer={answer}
                            decide={decide}
                            approval={approvalState(entries, index)}
                            onRetry={
                              entry === current && retryable?.role === "user"
                                ? () => submit(retryable.text)
                                : undefined
                            }
                          />
                        )}
                      </li>
                    </Fragment>
                  ),
                )}
            </ol>
          )}
          <form
            onSubmit={(event) => {
              event.preventDefault();
              submit(draft);
            }}
            className={
              empty
                ? "flex items-end gap-2 px-[18px] pb-[18px]"
                : "border-hair-soft flex items-end gap-2 border-t p-3"
            }
          >
            <label className="flex flex-1">
              <span className="sr-only">
                {asking ? placeholder : t("assistant.message")}
              </span>
              <textarea
                rows={empty ? 2 : 1}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    submit(draft);
                  }
                }}
                placeholder={placeholder}
                className={
                  empty
                    ? "border-hair bg-ground text-ink min-h-10 flex-1 resize-none rounded-lg border px-3 py-2 text-sm leading-normal"
                    : "border-hair bg-ground text-ink min-h-11 flex-1 resize-none rounded-[22px] border px-4 py-[11px] text-sm leading-normal"
                }
              />
            </label>
            {running && chat ? (
              <button
                type="button"
                aria-label={t("assistant.stop")}
                title={t("assistant.stop")}
                disabled={stop.isPending || !running.taskId}
                onClick={() =>
                  running.taskId &&
                  stop.mutate({ chat, taskId: running.taskId })
                }
                className="bg-primary text-on-primary flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-full border-0 disabled:opacity-60"
              >
                <StopSquare size={14} />
              </button>
            ) : empty ? (
              <button
                type="submit"
                disabled={!draft.trim() || !history.isSuccess}
                className={buttonClass("primary")}
              >
                {t("assistant.send")}
              </button>
            ) : (
              <button
                type="submit"
                aria-label={t("assistant.send")}
                title={t("assistant.send")}
                disabled={!draft.trim() || answer.isPending || decide.isPending}
                className="bg-primary text-on-primary flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-full border-0 disabled:cursor-default disabled:opacity-40"
              >
                <ArrowUp size={16} strokeWidth={2.2} />
              </button>
            )}
          </form>
          {sendRefused(send.error) && (
            <p role="alert" className="text-crit m-0 px-4 pb-3 text-[13px]">
              {t("assistant.notSent", { reason: send.error.message })}
            </p>
          )}
        </section>
      )}
      <button
        ref={toggleRef}
        type="button"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen(!open)}
        className="bg-primary text-on-primary flex min-h-[52px] cursor-pointer items-center gap-2.5 rounded-full pr-5 pl-4 font-semibold shadow-[0_8px_24px_rgb(28_25_23/0.22)]"
      >
        <span className="text-amber-soft flex">
          <Sparkle size={20} />
        </span>
        {t(open ? "assistant.close" : "assistant.open")}
      </button>
    </div>
  );
}
