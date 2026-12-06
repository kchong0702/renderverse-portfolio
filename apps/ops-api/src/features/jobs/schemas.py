from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, computed_field

from src.adapters.job_sources import JobPosting, PostingLine
from src.features.documents import DocumentContent, TailoredDocument
from src.features.jobs.enums import (
    Importance,
    JobStatus,
    Match,
    Preference,
    RunStatus,
    RunTrigger,
)
from src.features.preferences import CountryCode
from src.features.profile import AgentProfile


class Requirement(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    text: str = Field(min_length=1)
    """The requirement as the posting states it"""

    importance: Importance = Importance.REQUIRED
    """Whether the posting requires it or calls it nice to have"""

    match: Match
    """How well the profile meets it"""

    reason: str = ""
    """Why it is met, partly met or not met, in one sentence"""


class FitAnalysis(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    fit: int = Field(ge=0, le=100)
    """Fit score from 0 to 100, as analyse-job computes it"""

    requirements: list[Requirement] = Field(min_length=1)
    """Every requirement the posting states, mapped to the profile"""

    @computed_field
    @property
    def band(self) -> Literal["excellent", "good", "possible", "poor"]:
        """The fit score as a band, so the label always agrees with the score"""
        if self.fit >= 85:
            return "excellent"
        if self.fit >= 70:
            return "good"
        return "possible" if self.fit >= 50 else "poor"


class JobTerms(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    remote: bool | None
    """Whether the job is remote; None when the source didn't say"""

    country: CountryCode | None
    """The country the job is in; None when the source didn't say"""


class JobCreate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    external_id: str | None = Field(default=None, min_length=1, max_length=1000)
    """The posting's id at its source; adding it again refreshes the stored job"""

    source: str = Field(default="", max_length=50)
    """Where the posting was found"""

    title: str = Field(min_length=1, max_length=200)
    """Job title as posted"""

    company: str = Field(default="", max_length=200)
    """Employer name"""

    location: str = Field(default="", max_length=200)
    """Where the job is, such as Kuala Lumpur, hybrid"""

    salary: str = Field(default="", max_length=200)
    """Pay as the posting states it; empty when not stated"""

    url: str = Field(default="", max_length=2000)
    """Where to read the posting and apply"""

    posted_at: datetime | None = None
    """When the posting went up, if known"""

    analysis: FitAnalysis | None = None
    """How the posting fits the profile, when already analysed"""

    terms: JobTerms | None = None
    """Whether the job is remote and where, as its source gave them"""


class JobRead(JobCreate):
    id: UUID
    """The job's id"""

    status: JobStatus
    """Picked or only found by the agent, saved or dismissed"""

    seen_at: datetime | None
    """When the user first opened the job; None while it is new"""

    breaks: list[Preference] = Field(default_factory=list)
    """The user's current preferences its terms break"""


class JobList(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    jobs: list[JobRead]
    """Every job: picks that break no preference, then picks that break one, each
    best fit first, then jobs only found"""

    new_count: int
    """How many picks the user has not opened yet"""


class JobUpdate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: JobStatus | None = None
    """Save, dismiss or return the job to the agent's picks; None leaves it"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    """A new job title for a job added by hand; None leaves it"""

    company: str | None = Field(default=None, max_length=200)
    """A new employer name for a job added by hand; None leaves it"""

    seen: Literal[True] | None = None
    """Mark the job opened; one opened before keeps when it first was"""


class JobSearch(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    query: str | None = Field(default=None, max_length=200)
    """What to search for in place of the job agent's query"""

    location: str | None = Field(default=None, max_length=200)
    """Where to search in place of the job agent's location"""

    posted_within: Literal["day", "week", "month"] | None = None
    """Only postings this recent"""


class JobRunCreate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    run_after: AwareDatetime | None = None
    """The earliest the run may start; None starts it as soon as a worker is free"""

    search: JobSearch | None = None
    """The search the run hands find-jobs; None searches from the preferences"""


class JobRunQueued(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    """The queued run's id"""

    run_after: datetime
    """The earliest a worker may start it"""


class JobRunRead(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    """The run's id"""

    trigger: RunTrigger
    """What queued the run: the daily schedule, the Find button or the assistant"""

    status: RunStatus
    """How far the run has got"""

    run_after: datetime
    """The earliest a worker may claim it"""

    found: int
    """How many jobs find-jobs returned, ranked or not"""

    new: int
    """How many of them were not stored before"""

    matched: int
    """How many ranked jobs fit at or above the user's min_score and break no preference"""

    error: str
    """Why the last attempt failed; empty otherwise"""

    created_at: datetime
    """When it was queued"""

    finished_at: datetime | None
    """When it was done or failed; None while it is queued or running"""


class FindJobsInput(AgentProfile):
    search: JobSearch | None
    """Filters that replace the ones find-jobs builds from preferences"""


class AnalyseJobInput(AgentProfile):
    url: str
    """The posting analyse-job fetches and maps to the profile"""


class AnalyseJobOutput(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    analysis: FitAnalysis
    """How the posting fits; the harness also sends posting_lines and filters, unread"""


class JobSearchAnswer(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    jobs: list[JobPosting]
    """The jobs found, newest first, each once"""

    requests_left: int | None
    """Requests the user's key has left this period, if the source said"""


class MatchedJob(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    posting: JobPosting
    """The job as find-jobs' search returned it"""

    requirements: list[Requirement]
    """The agent's mapping of its requirements to the profile"""

    fit: int
    """Fit score from 0 to 100, computed by the harness"""


class FindJobsOutput(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    jobs: list[MatchedJob]
    """Jobs the agent ranked, best fit first"""

    unranked: list[JobPosting] = Field(default_factory=list)
    """Every other posting find-jobs' searches returned, each once"""


class SavedJob(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    """The job's id"""

    title: str
    """The job title"""

    company: str
    """The employer"""

    location: str
    """Where the job is"""

    salary: str
    """The pay, as the posting gives it"""

    url: str
    """Where the posting is"""

    posted_at: datetime | None
    """When it was posted, if known"""

    status: JobStatus
    """Picked or only found by the job agent, saved by the user, or dismissed"""

    fit: int | None
    """How well it fits the profile, out of 100; None until it is analysed"""


class SavedJobsAnswer(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    by_status: dict[JobStatus, int]
    """How many jobs of the company asked have each status, every status listed"""

    jobs: list[SavedJob]
    """The jobs asked for, best fit first, unanalysed ones last"""


class TargetJob(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    title: str
    """The job title"""

    company: str
    """The employer"""

    location: str
    """Where the job is"""

    url: str
    """Where the posting is"""

    requirements: list[Requirement]
    """What the posting asks for, as its analysis found; empty before an analysis"""


class CopiedForJob(DocumentContent):
    document_id: UUID
    """The copy's id"""

    job: TargetJob
    """The job the copy is for"""

    made: bool
    """Whether the copy was made for this copy_id, not the job's existing one"""

    rejected_changeset: bool
    """Whether starting over rejected the copy's pending changeset"""


class CopyForJobRequest(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    execute_tool: Literal["copy_for_job"]
    """career-consultant asks to copy the document it works on for a job"""

    document_id: UUID
    """The document to copy"""

    job_id: UUID
    """The job to copy it for"""

    start_over: bool = False
    """Start the job's copy over from the document, or from the one it was copied from
    when the document is the copy, keeping its draft as a version"""

    copy_id: UUID
    """The copy's id, or the kept version's when start_over resets a copy; the same
    each time the agent asks for the same copy"""


class TailorRead(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    resume: TailoredDocument
    """The job's résumé, copied from the master résumé"""

    cover_letter: TailoredDocument | None
    """The job's cover letter, copied from the master cover letter; None when
    there is no master cover letter, so only the résumé is tailored"""


__all__ = [
    "AnalyseJobInput",
    "AnalyseJobOutput",
    "CopiedForJob",
    "CopyForJobRequest",
    "FindJobsInput",
    "FindJobsOutput",
    "FitAnalysis",
    "JobCreate",
    "JobList",
    "JobPosting",
    "JobRead",
    "JobRunCreate",
    "JobRunQueued",
    "JobRunRead",
    "JobSearch",
    "JobSearchAnswer",
    "JobTerms",
    "JobUpdate",
    "PostingLine",
    "Requirement",
    "SavedJob",
    "SavedJobsAnswer",
    "TailorRead",
    "TargetJob",
]
