from __future__ import annotations

from uuid import UUID

from document_schema import DocumentKind
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import (
    Conflict,
    InvalidInput,
    NotFound,
    ServiceUnavailable,
)
from src.core.logging import get_logger
from src.core.runners import WorkflowRunner
from src.db.base import utcnow
from src.features.assistant.schemas import StartedTurn
from src.features.assistant.service import AssistantService
from src.features.documents import DocumentService, TailoredDocument
from src.features.documents.models import Document
from src.features.jobs.enums import JobStatus, Match, Preference, RunStatus, RunTrigger
from src.features.jobs.models import Job, JobRun
from src.features.jobs.repository import JobRepository
from src.features.jobs.schemas import (
    AnalyseJobInput,
    AnalyseJobOutput,
    FindJobsOutput,
    FitAnalysis,
    JobCreate,
    JobList,
    JobRead,
    JobRunCreate,
    JobRunRead,
    JobSearch,
    JobTerms,
    JobUpdate,
    TailorRead,
)
from src.features.preferences import PreferencesRead, PreferencesService, WorkMode
from src.features.profile import ProfileService
from src.features.settings import SettingsService

logger = get_logger(__name__)


def _tailor_request(job: JobRead, document: str) -> str:
    """The request asking career-consultant to tailor a document to the job, with the
    posting's requirements and the analysis's gaps"""
    at = f" at {job.company}" if job.company else ""
    lines = [f"Tailor this {document} to the {job.title} role{at}."]
    if job.url:
        lines.append(f"The posting: {job.url}")
    if job.analysis:
        lines += ["", "The posting's requirements:"]
        lines += [
            f"- {r.text} ({r.importance.replace('_', ' ')})"
            for r in job.analysis.requirements
        ]
        gaps = [r for r in job.analysis.requirements if r.match is not Match.MET]
        if gaps:
            lines += ["", "Gaps to close where the profile supports it:"]
            lines += [
                f"- {r.text} ({r.match.replace('_', ' ')}). {r.reason}".strip()
                for r in gaps
            ]
    return "\n".join(lines)


def _breaks(terms: JobTerms | None, preferences: PreferencesRead) -> list[Preference]:
    """The preferences the job's terms break; a term its source didn't give breaks
    none, and an empty preference accepts any"""
    if terms is None:
        return []
    modes = {WorkMode.REMOTE} if terms.remote else {WorkMode.ONSITE, WorkMode.HYBRID}
    breaks = []
    if (
        terms.remote is not None
        and preferences.work_modes
        and not modes & set(preferences.work_modes)
    ):
        breaks.append(Preference.WORK_MODE)
    if (
        terms.country is not None
        and preferences.countries
        and terms.country not in preferences.countries
    ):
        breaks.append(Preference.COUNTRY)
    return breaks


def _job_read(row: Job, preferences: PreferencesRead) -> JobRead:
    """The job as the API returns it, with the preferences it breaks"""
    job = JobRead.model_validate(row, from_attributes=True)
    return job.model_copy(update={"breaks": _breaks(job.terms, preferences)})


class JobService:
    def __init__(
        self,
        session: AsyncSession,
        profile: ProfileService,
        settings: SettingsService,
        documents: DocumentService,
        assistant: AssistantService,
        runner: WorkflowRunner,
    ):
        """Hold the session, a repository and the preferences on it, the profile,
        settings, documents and assistant services and the runner"""
        self._session = session
        self._repository = JobRepository(session)
        self._preferences = PreferencesService(session)
        self._profile = profile
        self._settings = settings
        self._documents = documents
        self._assistant = assistant
        self._runner = runner

    async def _read(self, row: Job) -> JobRead:
        """The job with the user's current preferences it breaks"""
        return _job_read(row, await self._preferences.get(row.user_id))

    async def jobs(self, user_id: UUID) -> JobList:
        """Every job: picks that break no preference, picks that break one, then jobs
        only found, with how many picks are new"""
        preferences = await self._preferences.get(user_id)
        jobs = sorted(
            (
                _job_read(row, preferences)
                for row in await self._repository.list_jobs(user_id)
            ),
            key=lambda job: (job.status is JobStatus.FOUND, bool(job.breaks)),
        )
        return JobList(
            jobs=jobs,
            new_count=sum(
                job.status == JobStatus.PICKED and job.seen_at is None for job in jobs
            ),
        )

    async def job(self, user_id: UUID, job_id: UUID) -> JobRead:
        """One of the user's jobs; NotFound when it is not theirs"""
        row = await self._repository.get_owned(Job, user_id, job_id)
        if row is None:
            raise NotFound("No such job")
        return await self._read(row)

    async def add(
        self, user_id: UUID, job: JobCreate, status: JobStatus = JobStatus.PICKED
    ) -> tuple[JobRead, bool]:
        """Store a posting, and whether it is new; one already stored under its
        external_id is refreshed in place and keeps its status unless it was only found"""
        stored = (
            await self._repository.get_job_at_source(user_id, job.external_id)
            if job.external_id
            else None
        )
        row = stored or Job(user_id=user_id, status=status)
        for field, value in job.model_dump(exclude={"analysis", "terms"}).items():
            setattr(row, field, value)
        row.analysis = job.analysis
        row.terms = job.terms
        if row.status is JobStatus.FOUND:
            row.status = status
        await self._repository.create(row)
        return await self._read(row), stored is None

    async def update(self, user_id: UUID, job_id: UUID, patch: JobUpdate) -> JobRead:
        """Save, dismiss or return a job to the picks, rename one added by hand, or
        mark it opened; InvalidInput when renaming a found job"""
        row = await self._repository.get_owned(Job, user_id, job_id)
        if row is None:
            raise NotFound("No such job")
        if (
            patch.title is not None or patch.company is not None
        ) and row.source != "manual":
            raise InvalidInput("Only a job added by hand can be renamed")
        if patch.status is not None:
            row.status = patch.status
        if patch.title is not None:
            row.title = patch.title
        if patch.company is not None:
            row.company = patch.company
        if patch.seen and row.seen_at is None:
            row.seen_at = utcnow()
        return await self._read(row)

    async def delete(self, user_id: UUID, job_id: UUID) -> None:
        """Remove one of the user's jobs; NotFound when it is not theirs"""
        row = await self._repository.get_owned(Job, user_id, job_id)
        if row is None:
            raise NotFound("No such job")
        await self._repository.delete(row)

    async def analyse(
        self, user_id: UUID, job_id: UUID, analysis: FitAnalysis
    ) -> JobRead:
        """Replace how a job fits the profile"""
        row = await self._repository.get_owned(Job, user_id, job_id)
        if row is None:
            raise NotFound("No such job")
        row.analysis = analysis
        return await self._read(row)

    async def latest_run(self, user_id: UUID) -> JobRunRead:
        """The user's most recently queued run with its status; NotFound before the
        first"""
        run = await self._repository.get_latest_run(user_id)
        if run is None:
            raise NotFound("The job agent has not run yet")
        return JobRunRead.model_validate(run, from_attributes=True)

    async def queue_run(
        self, user_id: UUID, trigger: RunTrigger, run: JobRunCreate
    ) -> JobRunRead:
        """Queue a run of find-jobs for a worker; Conflict while one with the same
        trigger is queued"""
        try:
            queued = await self._repository.create_queued_run(
                user_id, trigger, run.search, run.run_after
            )
        except IntegrityError as error:
            raise Conflict("A job agent run is already queued") from error
        return JobRunRead.model_validate(queued, from_attributes=True)

    async def find(self, user_id: UUID, search: JobSearch | None) -> JobRunRead:
        """Queue a manual run of find-jobs on the search; Conflict while a run is
        running or a manual one is queued"""
        if await self._repository.has_running_run(user_id):
            raise Conflict("The job agent is already running")
        return await self.queue_run(
            user_id, RunTrigger.MANUAL, JobRunCreate(search=search)
        )

    async def cancel_run(self, user_id: UUID, run_id: UUID) -> None:
        """Remove one of the user's queued runs; NotFound when it is not theirs,
        Conflict once a worker has taken it or it ended"""
        row = await self._repository.get_owned(JobRun, user_id, run_id)
        if row is None:
            raise NotFound("No such run")
        if row.status is not RunStatus.QUEUED:
            raise Conflict("The run has already started")
        await self._repository.delete(row)

    async def save_results(
        self, run: JobRun, reply: FindJobsOutput, source: str
    ) -> None:
        """Store ranked jobs as picks and other new postings as found, cut to fit or
        skipped when the URL is too long, count them on the run, and delete found jobs
        the run didn't find unless it found none"""
        storable = []
        for posting, job in [
            *((job.posting, job) for job in reply.jobs),
            *((posting, None) for posting in reply.unranked),
        ]:
            if len(posting.apply_url) > 2000:
                logger.warning(
                    "job_url_too_long", run_id=str(run.id), posting_id=posting.id
                )
            else:
                storable.append((posting, job))
        added = []
        for posting, job in storable:
            if job is None and await self._repository.get_job_at_source(
                run.user_id, posting.id
            ):
                continue
            added.append(
                await self.add(
                    run.user_id,
                    JobCreate(
                        external_id=posting.id,
                        source=source,
                        title=posting.title[:200],
                        company=posting.company[:200],
                        location=(
                            f"{posting.location}, remote"
                            if posting.remote
                            else posting.location
                        )[:200],
                        url=posting.apply_url,
                        posted_at=posting.posted_at,
                        analysis=None
                        if job is None
                        else FitAnalysis(fit=job.fit, requirements=job.requirements),
                        terms=JobTerms(remote=posting.remote, country=posting.country),
                    ),
                    JobStatus.FOUND if job is None else JobStatus.PICKED,
                )
            )
        min_score = (await self._preferences.get(run.user_id)).min_score
        run.found = len(storable)
        run.new = sum(created for _, created in added)
        run.matched = sum(
            job.analysis is not None
            and job.analysis.fit >= min_score
            and not job.breaks
            for job, _ in added
        )
        if storable:
            await self._repository.delete_found_except(
                run.user_id, {posting.id for posting, _ in storable}
            )

    async def analyse_posting(self, user_id: UUID, job_id: UUID) -> JobRead:
        """Run analyse-job on the job's posting and the profile, and store the
        analysis in place of any earlier one"""
        job = await self.job(user_id, job_id)
        if not job.url:
            raise InvalidInput("This job has no posting URL to analyse")
        profile = await self._profile.agent_profile(user_id)
        metadata = await self._settings.run_metadata(user_id)
        await self._session.commit()
        output = await self._runner.run_workflow(
            user_id,
            "analyse-job",
            data=AnalyseJobInput(
                url=job.url,
                profile_facts=profile.profile_facts,
                preferences=profile.preferences,
            ),
            metadata=metadata,
        )
        try:
            reply = AnalyseJobOutput.model_validate(output)
        except ValidationError as error:
            raise ServiceUnavailable(
                "ezcareer-harness did not answer analyse-job; try again later"
            ) from error
        return await self.analyse(user_id, job_id, reply.analysis)

    async def _copies(self, user_id: UUID, job_id: UUID) -> list[tuple[Document, str]]:
        """The job's copies of the master résumé and any master cover letter, each with
        the request tailoring it; Conflict without a master résumé"""
        job = await self.job(user_id, job_id)
        name = job.company or job.title
        resume = await self._documents.copy_for_job(
            user_id, job_id, DocumentKind.RESUME, f"Résumé for {name}"[:200]
        )
        if resume is None:
            raise Conflict(
                "No master résumé to tailor. Mark a résumé as master in Documents first."
            )
        letter = await self._documents.copy_for_job(
            user_id, job_id, DocumentKind.COVER_LETTER, f"Cover letter for {name}"[:200]
        )
        return [
            (document, _tailor_request(job, kind))
            for document, kind in [(resume, "résumé"), (letter, "cover letter")]
            if document
        ]

    async def tailor(self, user_id: UUID, job_id: UUID, timezone: str) -> TailorRead:
        """Start a turn tailoring each of the job's copies on its own thread, saying of
        each whether one now tailors it; the error that stops one starting"""
        resume, *letter = [
            TailoredDocument(
                document_id=document.id,
                tailoring=isinstance(
                    await self._assistant.edit(user_id, document, request, timezone),
                    StartedTurn,
                ),
            )
            for document, request in await self._copies(user_id, job_id)
        ]
        return TailorRead(resume=resume, cover_letter=letter[0] if letter else None)


__all__ = ["JobService"]
