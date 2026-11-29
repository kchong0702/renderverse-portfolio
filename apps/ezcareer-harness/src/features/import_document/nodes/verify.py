from base64 import b64decode
from hashlib import sha256

from document_schema import (
    Asset,
    Design,
    DocumentKind,
    MediaType,
    Photo,
    ResumeContent,
    ResumeDocument,
)
from pydantic import ValidationError

from src.features.import_document.checks import (
    check_coverage,
    check_order,
    check_verbatim,
)
from src.features.import_document.configurations import ImportResumeConfigurations
from src.features.import_document.state import ImportState
from src.shared.checks import CheckError, CheckRule, report_check

CHECKS = {
    "verbatim": check_verbatim,
    "coverage": check_coverage,
    "order": check_order,
}
"""Every check the import-resume configurations.yaml may turn on, by name"""


def verify(
    state: ImportState, configurations: ImportResumeConfigurations
) -> ImportState:
    """Checks the last reply against the file's lines and, once it passes, makes the
    draft in the suggested template with the file's photo; errors go to the LLM"""
    if (reply := state["structured_response"]) is None:
        return report_check(
            [CheckError(rule=CheckRule.SCHEMA, at="", message=state["parsing_error"])]
        )
    if errors := [
        error
        for name in configurations.checks
        for error in CHECKS[name](reply, state["pdf_lines"], configurations)
    ]:
        return report_check(errors)
    photo = state["photo"] and sha256(b64decode(state["photo"])).hexdigest()
    try:
        document = ResumeDocument(
            kind=DocumentKind.RESUME,
            content=ResumeContent(
                blocks=[Photo(kind="photo", id="photo", file=photo), *reply.blocks]
                if photo
                else reply.blocks
            ),
            design=Design(template=state["suggestion"].template),
            assets={photo: Asset(media_type=MediaType.PNG)} if photo else {},
        )
    except ValidationError as error:
        return report_check(
            [
                CheckError(
                    rule=CheckRule.SCHEMA,
                    at="/".join(str(part) for part in issue["loc"]),
                    message=issue["msg"],
                )
                for issue in error.errors()
            ]
        )
    return {**report_check([]), "document": document}
