"""Project import, contract, documents, preparation and migration."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.datastructures import FormData, UploadFile

from ..paths import MAX_FILE, MAX_FILES, MAX_UPLOAD, AppError
from ..projects import Projects, project_view
from ..store import Store


async def uploaded_project(form: FormData) -> tuple[str, list[tuple[str, bytes]]]:
    uploads = form.getlist("files")
    if not uploads or any(not isinstance(file, UploadFile) for file in uploads):
        raise AppError("Ajoutez les fichiers du projet.")
    try:
        paths = json.loads(form.get("paths", "null"))
    except (ValueError, TypeError) as exc:
        raise AppError("Liste de chemins invalide.") from exc
    if paths is not None and (not isinstance(paths, list) or len(paths) != len(uploads)
                              or any(not isinstance(path, str) for path in paths)):
        raise AppError("Les chemins ne correspondent pas aux fichiers.")
    values, total = [], 0
    for index, upload in enumerate(uploads):
        value = await upload.read(MAX_UPLOAD + 1)
        total += len(value)
        if total > MAX_UPLOAD:
            raise AppError("Le dépôt dépasse 64 Mio.")
        values.append((paths[index] if paths is not None else upload.filename or "", value))
    name = form.get("name") or Path(uploads[0].filename or "Projet").stem
    if not isinstance(name, str):
        raise AppError("Nom de projet invalide.")
    return name, values


def project_router(store: Store, projects: Projects) -> APIRouter:
    router = APIRouter()

    @router.get("/api/projects")
    def list_projects():
        return [project_view(record) for record in store.list("project")]

    @router.post("/api/projects", status_code=201)
    async def import_project(request: Request):
        async with request.form(max_files=MAX_FILES, max_fields=8) as form:
            name, values = await uploaded_project(form)
            return projects.import_files(name, values)

    @router.get("/api/projects/{identifier}")
    def get_project(identifier: str):
        return project_view(store.get(identifier, "project"))

    @router.put("/api/projects/{identifier}/contract")
    async def save_contract(identifier: str, request: Request):
        try:
            value = await request.json()
        except ValueError as exc:
            raise AppError("Le contrat doit être un document JSON.") from exc
        return projects.update(identifier, value)

    @router.post("/api/projects/{identifier}/attachments")
    async def attach_document(identifier: str, request: Request):
        async with request.form(max_files=1, max_fields=2) as form:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise AppError("Ajoutez un document.")
            return projects.attach(identifier, form.get("role", ""), file.filename or "",
                                   await file.read(MAX_FILE + 1))

    @router.post("/api/projects/{identifier}/prepare", status_code=201)
    def prepare_mission(identifier: str):
        return projects.prepare(identifier)

    @router.post("/api/projects/{identifier}/migrate", status_code=201)
    def migrate_project(identifier: str):
        return projects.migrate(identifier)

    return router
