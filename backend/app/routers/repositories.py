from __future__ import annotations

import uuid
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.dependencies import get_db
from app.models import User
from app.schemas.repository import (
    GitUrlRequest,
    RepositoryCreate,
    RepositoryListResponse,
    RepositoryResponse,
)
from app.schemas.scan import ScanListResponse
from app.services.repository_services import (
    RepositoryAlreadyConnectedError,
    count_repositories_by_user,
    create_repository,
    delete_repository,
    get_repositories_by_user,
    get_repository,
    get_repository_by_id,
)
from app.services.scan_services import (
    count_scans_by_repository,
    get_scans_by_repository,
    has_active_scan,
    to_scan_response,
)
from app.services.user_services import get_current_user

log = structlog.get_logger()

router = APIRouter(prefix="/api/repositories", tags=["repositories"])

REPOSITORY_ALREADY_CONNECTED = "This repository is already connected."


@router.post("", response_model=RepositoryResponse, status_code=201)
def connect_repository(
    body: GitUrlRequest,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> RepositoryResponse:
    source_ref = str(body.url)

    if get_repository(session, current_user.id, source_ref) is not None:
        raise HTTPException(status_code=409, detail=REPOSITORY_ALREADY_CONNECTED)

    try:
        repository = create_repository(
            session,
            RepositoryCreate(
                user_id=current_user.id,
                name=body.name,
                source_type="git_url",
                source_ref=source_ref,
            ),
        )
    except RepositoryAlreadyConnectedError:
        raise HTTPException(status_code=409, detail=REPOSITORY_ALREADY_CONNECTED) from None

    log.info("repository.connected", repo_id=str(repository.id))
    return RepositoryResponse.model_validate(repository)


@router.get("", response_model=RepositoryListResponse)
def list_repositories(
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RepositoryListResponse:
    repositories = get_repositories_by_user(session, current_user.id, limit, offset)
    total = count_repositories_by_user(session, current_user.id)
    return RepositoryListResponse(
        items=[
            RepositoryResponse(
                id=repo.id,
                name=repo.name,
                source_type=repo.source_type,
                source_ref=repo.source_ref,
                last_scan_status=last_scan_status,
            )
            for repo, last_scan_status in repositories
        ],
        total=total,
    )


@router.delete("/{repository_id}", status_code=204)
def disconnect_repository(
    repository_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Response:
    repository = get_repository_by_id(session, repository_id, current_user.id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    if has_active_scan(session, repository_id, current_user.id):
        raise HTTPException(
            status_code=409,
            detail="Cannot disconnect a repository while one of its scans is queued or running",
        )

    delete_repository(session, repository_id, current_user.id)
    log.info("repository.disconnected", repo_id=str(repository_id))
    return Response(status_code=204)


@router.get("/{repository_id}/scans", response_model=ScanListResponse)
def list_repository_scans(
    repository_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ScanListResponse:
    repository = get_repository_by_id(session, repository_id, current_user.id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    scans = get_scans_by_repository(session, repository_id, current_user.id, limit, offset)
    total = count_scans_by_repository(session, repository_id, current_user.id)
    return ScanListResponse(
        items=[to_scan_response(scan) for scan in scans],
        total=total,
    )
