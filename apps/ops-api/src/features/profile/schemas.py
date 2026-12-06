from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from src.features.preferences.enums import WorkMode
from src.features.preferences.schemas import Salary
from src.features.preferences.types import CountryCode
from src.features.profile.enums import ChangeChoice, ChangeKind, EntryKind
from src.features.profile.types import (
    ChangeField,
    EntryEnd,
    FactId,
    FieldValue,
    Highlight,
    Link,
    LooseMonth,
    Tool,
    YearMonth,
    clipped,
)


class ProfileLink(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    label: str = Field(min_length=1, max_length=40)
    """What the link is for, such as LinkedIn or GitHub"""

    url: Link
    """Where it points"""


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    target_roles: str = ""
    """Job titles the user is looking for; empty leaves them to the profile"""

    location: str = ""
    """City or region the user wants to work in; empty searches whole countries"""

    work_modes: list[WorkMode] = Field(default_factory=list)
    """Work modes the user accepts; empty accepts any"""

    countries: list[CountryCode] = Field(default_factory=list)
    """Countries the user wants to work in; empty accepts any"""

    authorised_countries: list[CountryCode] = Field(default_factory=list)
    """Countries the user may work in without visa sponsorship"""

    min_salary: Salary | None = None
    """Lowest pay the user accepts"""


class ProfileRead(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str
    """Full name as it goes on a résumé"""

    headline: str
    """One line under the name"""

    location: str
    """Where the user lives"""

    email: str
    """Contact email for documents"""

    phone: str
    """Contact phone for documents"""

    links: list[ProfileLink]
    """Up to three labelled links, such as LinkedIn"""

    summary: str
    """A short paragraph about the user"""


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str | None = Field(default=None, max_length=200)
    """New full name; None leaves it unchanged"""

    headline: str | None = Field(default=None, max_length=200)
    """New headline; None leaves it unchanged"""

    location: str | None = Field(default=None, max_length=200)
    """New location; None leaves it unchanged"""

    email: str | None = Field(default=None, max_length=320)
    """New contact email; None leaves it unchanged"""

    phone: str | None = Field(default=None, max_length=50)
    """New contact phone; None leaves it unchanged"""

    links: list[ProfileLink] | None = Field(default=None, max_length=3)
    """Replaces every link, at most three; None leaves them unchanged"""

    summary: str | None = None
    """New summary; None leaves it unchanged"""


class EntryWrite(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    title: str = Field(min_length=1, max_length=200)
    """Job title, degree or project name"""

    organisation: str = Field(default="", max_length=200)
    """Employer, school, or who the project was for"""

    location: str = Field(default="", max_length=200)
    """Where it took place"""

    start: YearMonth | None = None
    """First month"""

    end: EntryEnd | None = None
    """Last month, or present; not before start"""

    summary: str = ""
    """One line about it; a project's tagline"""

    highlights: list[Highlight] = Field(default_factory=list)
    """What the user achieved, one sentence each"""

    link: Link | None = None
    """Where a project can be seen live; only projects use it"""

    code_link: Link | None = None
    """Where a project's code is; only projects use it"""

    tools: list[Tool] = Field(default_factory=list, max_length=20)
    """Languages, frameworks and tools a project used; only projects use it"""

    archived: bool = False
    """Kept but left out of what the agents see"""

    on_site: bool = False
    """Shown on the portfolio site from the next release; only projects use it"""

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Self:
        """Reject an end month earlier than the start month"""
        if self.start and self.end and self.end != "present" and self.end < self.start:
            raise ValueError("end must not be before start")
        return self


class EntryCreate(EntryWrite):
    kind: EntryKind
    """Role, education or project; fixed once created"""


class EntryRead(EntryCreate):
    id: UUID
    """The entry's id"""

    image_id: UUID | None = None
    """A project's cover image on the site, set through the portfolio"""

    video_id: UUID | None = None
    """A project's video on the site, set through the portfolio"""


class SkillWrite(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str = Field(min_length=1, max_length=100)
    """The skill or spoken language, such as Python or Malay"""

    group: str = Field(default="", max_length=100)
    """Heading it sits under, such as Platform or Spoken languages"""

    archived: bool = False
    """Kept but left out of what the agents see"""


class SkillRead(SkillWrite):
    id: UUID
    """The skill's id"""


class ProfileFact(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    id: FactId
    """Key the agents cite as fact:<id>"""

    text: str
    """The fact in the user's words"""

    start: YearMonth | None = None
    """When a job began; years of experience count these spans"""

    end: EntryEnd | None = None
    """When the job ended, or present"""


class AgentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    profile_facts: list[ProfileFact]
    """What the user has done and knows, without archived items"""

    preferences: Preferences
    """What the user wants from a job"""


class ExportFile(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str
    """The file's name in the export, such as Positions.csv"""

    rows: list[dict[str, str]]
    """Each row as column name to value"""


class ProfileExport(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    files: list[ExportFile]
    """The profile, job, education, project and skill files"""

    name: Annotated[str, clipped(200)]
    """Full name from the export's profile; empty when it has none"""

    email: Annotated[str, clipped(320)]
    """The primary email, else the first; empty when it has none"""

    phone: Annotated[str, clipped(50)]
    """The first phone number; empty when it has none"""


class ImportProfileInput(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    files: list[ExportFile]
    """The export's profile, job, education, project and skill files"""


class ImportedAbout(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: Annotated[str, clipped(200)] = ""
    """Full name; empty when the import has none"""

    headline: Annotated[str, clipped(200)] = ""
    """One line under the name"""

    location: Annotated[str, clipped(200)] = ""
    """Where the user lives"""

    email: Annotated[str, clipped(320)] = ""
    """Contact email"""

    phone: Annotated[str, clipped(50)] = ""
    """Contact phone"""

    summary: str = ""
    """A short paragraph about the user"""

    links: list[ProfileLink] = Field(default_factory=list)
    """Labelled links, such as LinkedIn"""


class ImportedEntry(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: EntryKind
    """Role, education or project"""

    title: Annotated[str, clipped(200)] = Field(min_length=1)
    """Job title, degree or project name"""

    organisation: Annotated[str, clipped(200)] = ""
    """Employer, school, or who the project was for"""

    location: Annotated[str, clipped(200)] = ""
    """Where it took place"""

    start: LooseMonth | None = None
    """First month, or only its year"""

    end: LooseMonth | Literal["present"] | None = None
    """Last month or only its year, or present"""

    summary: str = ""
    """One line about it"""

    highlights: list[Highlight] = Field(default_factory=list)
    """What the user achieved, one sentence each"""

    link: Link | None = None
    """Where a project can be seen live"""

    code_link: Link | None = None
    """Where a project's code is"""

    tools: list[Annotated[str, StringConstraints(min_length=1), clipped(50)]] = Field(
        default_factory=list, max_length=20
    )
    """Languages, frameworks and tools a project used"""


class ImportedSkill(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: Annotated[str, clipped(100)] = Field(min_length=1)
    """The skill or spoken language"""

    group: Annotated[str, clipped(100)] = ""
    """Heading it sits under"""


class ImportedProfile(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    about: ImportedAbout = Field(default_factory=ImportedAbout)
    """The user's details"""

    entries: list[ImportedEntry] = Field(default_factory=list)
    """Roles, education and projects"""

    skills: list[ImportedSkill] = Field(default_factory=list)
    """Skills and spoken languages"""


class FieldChangeRead(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: Literal[ChangeKind.FIELD] = ChangeKind.FIELD
    """A field whose imported value differs from the current one"""

    id: UUID
    """The change's id"""

    import_id: UUID
    """The import it came from last"""

    entry_id: UUID | None
    """The entry it would change; None for the profile's own details"""

    field: ChangeField
    """Which field"""

    current: FieldValue
    """The field's value when the import ran"""

    conflict: FieldValue
    """The import's value"""


class MatchChangeRead(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: Literal[ChangeKind.MATCH] = ChangeKind.MATCH
    """An imported entry that may be one already there"""

    id: UUID
    """The change's id"""

    import_id: UUID
    """The import it came from last"""

    entry_id: UUID
    """The entry it may be"""

    entry: ImportedEntry
    """What the import brought"""


ChangeRead = Annotated[FieldChangeRead | MatchChangeRead, Field(discriminator="kind")]
"""A pending change from an import"""


class ChangeAnswer(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    """The change answered"""

    choice: ChangeChoice
    """current or conflict for a field; same or different for a match"""


class ChangeAnswers(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    answers: list[ChangeAnswer] = Field(min_length=1)
    """One answer per change settled"""


class NetworkingText(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    text: str
    """Copy to paste into a job portal"""

    fact_ids: list[FactId]
    """The facts it was written from"""


class NetworkingDescription(NetworkingText):
    fact: FactId
    """The role or project it describes"""


class NetworkingCopy(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    headline: NetworkingText | None = None
    """One line under the name; None until written"""

    summary: NetworkingText | None = None
    """The About paragraph; None until written"""

    descriptions: list[NetworkingDescription] = Field(default_factory=list)
    """A description for each role and project"""


class NetworkingRead(NetworkingCopy):
    profession: str
    """The profession the copy is written for"""


class NetworkingWrite(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    profession: str = Field(max_length=200)
    """The profession the copy is written for, such as Senior Backend Engineer"""

    only: Literal["headline", "summary"] | FactId | None = None
    """Rewrite only the headline, summary or one role's or project's description;
    None for all"""


class WriteNetworkingInput(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    profession: str
    """The profession the copy is written for"""

    profile_facts: list[ProfileFact]
    """Every fact, archived ones included"""

    only: str | None
    """headline, summary or a fact id to rewrite only that; None for all"""


class AboutEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    kind: Literal["about"]
    """Set one of the user's details"""

    field: Literal["name", "headline", "location", "email", "phone", "summary"]
    """Which detail"""

    value: str
    """Its new value"""


class EntryEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    kind: Literal["entry"]
    """Set one field of an existing role, education or project"""

    fact: str
    """The entry's fact id, such as role-<uuid>"""

    field: Literal[
        "title",
        "organisation",
        "location",
        "start",
        "end",
        "summary",
        "highlights",
        "link",
        "code_link",
        "tools",
    ]
    """Which field"""

    value: FieldValue
    """Its new value: text, every line for highlights or tools, or None to clear"""


class NewEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    kind: Literal["new_entry"]
    """Add a role, education or project"""

    entry: ImportedEntry
    """The entry to add"""


class NewSkill(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    kind: Literal["new_skill"]
    """Add a skill"""

    name: str
    """The skill or spoken language"""

    group: str = ""
    """Heading it sits under"""


class NewLink(ProfileLink):
    kind: Literal["new_link"]
    """Add a labelled link to the user's details"""


ProfileEdit = Annotated[
    AboutEdit | EntryEdit | NewEntry | NewSkill | NewLink, Field(discriminator="kind")
]
"""One change career-director proposes to the user's details"""


class UpdateProfileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    edits: list[ProfileEdit] = Field(min_length=1)
    """Every change to make"""

    source: str = ""
    """The title of the document the changes come from; empty when the user asked"""


class ProfileSyncPreview(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    edits: list[ProfileEdit]
    """What syncing would change, saving nothing"""


class ProfileUpdated(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    saved: int
    """How many changes were saved"""


class ApprovalRow(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    edit: ProfileEdit
    """The change"""

    entry: str | None
    """The entry's organisation, else its title; None for any other change"""

    current: FieldValue
    """What the field holds now, read from the database; None for an addition"""


class ProfileApproval(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["profile_approval"] = "profile_approval"
    """The run paused for the user to approve changes to their details"""

    task_id: str
    """The paused task; the decision goes back on it"""

    source: str
    """The title of the document the changes come from; empty when the user asked"""

    rows: list[ApprovalRow]
    """One row per change"""


class ProfileSaved(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    status: Literal["profile_saved"] = "profile_saved"
    """The run saved changes to the user's details"""

    saved: int
    """How many"""


class ProfileDecision(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    approve: bool
    """True saves the changes, False cancels them"""

    message: str | None = Field(default=None, max_length=4000)
    """What the user typed instead of approving; the model gets it as the reason"""


__all__ = [
    "AboutEdit",
    "AgentProfile",
    "ApprovalRow",
    "ChangeAnswer",
    "ChangeAnswers",
    "ChangeRead",
    "EntryCreate",
    "EntryEdit",
    "EntryRead",
    "EntryWrite",
    "ExportFile",
    "FieldChangeRead",
    "ImportProfileInput",
    "ImportedAbout",
    "ImportedEntry",
    "ImportedProfile",
    "ImportedSkill",
    "MatchChangeRead",
    "NetworkingCopy",
    "NetworkingDescription",
    "NetworkingRead",
    "NetworkingText",
    "NetworkingWrite",
    "NewEntry",
    "NewLink",
    "NewSkill",
    "Preferences",
    "ProfileApproval",
    "ProfileDecision",
    "ProfileEdit",
    "ProfileExport",
    "ProfileFact",
    "ProfileLink",
    "ProfileRead",
    "ProfileSaved",
    "ProfileSyncPreview",
    "ProfileUpdate",
    "ProfileUpdated",
    "SkillRead",
    "SkillWrite",
    "UpdateProfileArgs",
    "WriteNetworkingInput",
]
