from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Request, status
from fastapi.responses import FileResponse

from src.core.auth import CurrentUserDep
from src.core.exceptions import NotFound
from src.db.session import SessionDep
from src.features.files.enums import MediaType
from src.features.files.service import FileService

router = APIRouter(prefix="/files", tags=["files"])


def get_file_service(session: SessionDep, request: Request) -> FileService:
    """The files service on the request's database session and the app's storage"""
    return FileService(session, request.app.state.storage)


@router.put("/{user_id}/{sha256}", status_code=status.HTTP_204_NO_CONTENT)
async def receive_upload(
    user_id: UUID,
    sha256: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    content_type: Annotated[MediaType, Header()],
    request: Request,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service)],
) -> None:
    """The local storage's upload target for the user's own files; 404 once R2 is
    set up"""
    if user_id != user.id:
        raise NotFound("No such file")
    await service.receive_upload(user.id, sha256, content_type, request.stream())


@router.get("/{user_id}/{sha256}")
async def read_file(
    user_id: UUID,
    sha256: str,
    expires: int,
    signature: str,
    service: Annotated[FileService, Depends(get_file_service)],
) -> FileResponse:
    """The local storage's signed download URL, for browsers and artifact-service;
    404 once R2 is set up or when the signature is wrong or expired"""
    path, media_type = await service.signed_file(user_id, sha256, expires, signature)
    return FileResponse(path, media_type=media_type)
