from typing import Dict, List, Optional, Union
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, status, File, UploadFile, Depends
from fastapi.responses import FileResponse
from sqlalchemy.engine import Row

from app.api.dependencies.auth_utils import get_current_user
from app.api.dependencies.repositories import get_repository
from app.core.exceptions import http_400, http_404
from app.db.repositories.auth.auth import AuthRepository
from app.db.repositories.documents.documents import (
    DocumentRepository,
    perm_delete as perm_delete_file,
)
from app.db.repositories.documents.documents_metadata import DocumentMetadataRepository
from app.schemas.auth.bands import TokenData
from app.schemas.documents.documents_metadata import DocumentMetadataRead
from app.logs.logger import docflow_logger
from app.search import index as search_index

router = APIRouter(tags=["Document"])


@router.post(
    "/upload",
    response_model=None,
    status_code=status.HTTP_201_CREATED,
    name="upload_document",
)
async def upload(
    background: BackgroundTasks,
    files: List[UploadFile] = File(...),
    folder: Optional[str] = None,
    repository: DocumentRepository = Depends(DocumentRepository),
    metadata_repository: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user_repository: AuthRepository = Depends(get_repository(AuthRepository)),
    user: TokenData = Depends(get_current_user),
) -> Union[List[DocumentMetadataRead], List[Dict[str, str]]]:
    """
    Uploads a document to the specified folder.

    Args:
        files (List[UploadFile]): The files to be uploaded.
        folder (Optional[str]): The folder where the document will be stored. Defaults to None.
        repository (DocumentRepository): The repository for managing documents.
        metadata_repository (DocumentMetadataRepository): The repository for managing document
            metadata.
        user_repository (AuthRepository): The repository for managing user authentication.
        user (TokenData): The token data of the authenticated user.

    Returns:
        Union[DocumentMetadataRead, Dict[str, str]]: If the file is added, returns the
            uploaded document metadata.
            If the file is updated, returns the patched document metadata.
            Otherwise, returns a response dictionary.

    Raises:
        HTTP_400: If no input file is provided.
    """

    if not files:
        raise http_400(msg="No input files provided...")

    responses = []
    for file in files:
        response = await repository.upload(
            metadata_repo=metadata_repository,
            user_repo=user_repository,
            file=file,
            folder=folder,
            user=user,
        )
        if response["response"] == "file_added":
            saved = await metadata_repository.upload(document_upload=response["upload"])
        elif response["response"] == "file_updated":
            saved = await metadata_repository.patch(
                document=response["upload"]["name"],
                document_patch=response["upload"],
                owner=user,
                user_repo=user_repository,
                is_owner=response["is_owner"],
            )
        else:
            continue  # unchanged re-upload: nothing to save or reindex
        responses.append(saved)
        # Read the bytes now: the upload is closed by the time background tasks run.
        await file.seek(0)
        await metadata_repository.session.commit()  # before the index sync reads it
        background.add_task(
            search_index.run_sync,
            search_index.index_upload,
            saved.id,
            await file.read(),
            file.content_type,
            file.filename,
        )
    return responses


@router.get(
    "/file/{file_name}/download",
    status_code=status.HTTP_200_OK,
    name="download_document",
)
async def download(
    file_name: str,
    repository: DocumentRepository = Depends(DocumentRepository),
    metadata_repository: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> object:
    """
    Downloads a document with the specified file name.

    Args:
        file_name (str): The name of the file to be downloaded.
        repository (DocumentRepository): The repository for managing documents.
        metadata_repository (DocumentMetadataRepository): The repository for managing document metadata.
        user (TokenData): The token data of the authenticated user.

    Returns:
        dict: {"url": presigned GET URL, "expires_in": seconds}. The browser downloads
        straight from storage; the file never passes through the API.

    Raises:
        HTTP_400: If no file name is provided.
        HTTP_404: If no file with the specified name is found.
    """

    if not file_name:
        raise http_400(msg="No file name...")
    try:
        get_document_metadata = dict(
            await metadata_repository.get(document=file_name, owner=user)
        )

        return await repository.download(
            s3_url=get_document_metadata["s3_url"], name=get_document_metadata["name"]
        )
    except Exception as e:
        raise http_404(msg=f"No file with {file_name}") from e


@router.get(
    "/trash",
    status_code=status.HTTP_200_OK,
    response_model=None,
    name="list_of_bin",
)
async def list_bin(
    metadata_repo: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    owner: TokenData = Depends(get_current_user),
) -> Dict[str, List[Row | Row] | int]:
    """
    List bin.

    Args:
        metadata_repo: The document metadata repository.
        owner: The token data of the owner.

    Returns:
        Dict[str, List[Row | Row] | int]: The list of bin.

    """

    return await metadata_repo.bin_list(owner=owner)


@router.delete(
    "/trash",
    status_code=status.HTTP_204_NO_CONTENT,
    name="empty_trash",
)
async def empty_trash(
    background: BackgroundTasks,
    metadata_repo: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> None:
    """
    Deletes all documents in the trash bin for the authenticated user.

    Args:
        metadata_repo (DocumentMetadataRepository): The repository for accessing document metadata.
        user (TokenData): The token data of the authenticated user.

    Returns:
        None
    """

    # Ids first: emptying removes the rows the index sync would look up.
    trashed = [doc.id for doc in (await metadata_repo.bin_list(owner=user))["response"]]
    await metadata_repo.empty_bin(owner=user)
    await metadata_repo.session.commit()  # before the index sync reads it
    for doc_id in trashed:
        background.add_task(
            search_index.run_sync, search_index.refresh_document, doc_id
        )


@router.delete(
    "/trash/{file_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    name="permanently_delete_doc",
)
async def perm_delete(
    background: BackgroundTasks,
    file_name: str = None,
    delete_all: bool = False,
    metadata_repository: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> None:
    """
    Permanently deletes a document.

    Args:
        file_name (str, optional): The name of the file to be permanently deleted. Defaults to None.
        delete_all (bool): Flag indicating whether to delete all documents in the bin. Defaults to False.
        metadata_repository (DocumentMetadataRepository): The repository for managing document metadata.
        user (TokenData): The token data of the authenticated user.

    Returns:
        None: If the file is permanently deleted.

    Raises:
        HTTP_404: If no file with the specified name is found.
    """

    try:
        get_documents_metadata = dict(await metadata_repository.bin_list(owner=user))
        trashed = [
            doc.id
            for doc in get_documents_metadata["response"]
            if delete_all or doc.name == file_name
        ]
        if len(get_documents_metadata["response"]) > 0:
            await perm_delete_file(
                file=file_name,
                delete_all=delete_all,
                meta_repo=metadata_repository,
                user=user,
            )
            await metadata_repository.session.commit()  # before the index sync reads it
            for doc_id in trashed:
                background.add_task(
                    search_index.run_sync, search_index.refresh_document, doc_id
                )

    except Exception as e:
        docflow_logger.warning(f"Permanent delete of {file_name!r} failed: {e!r}")
        raise http_404(msg=f"No file with {file_name}") from e


@router.post(
    "/restore/{file}",
    status_code=status.HTTP_200_OK,
    response_model=DocumentMetadataRead,
    name="restore_from_bin",
)
async def restore_bin(
    background: BackgroundTasks,
    file: str,
    metadata_repo: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> DocumentMetadataRead:
    """
    Restore bin.

    Args:
        file: The file to restore.
        metadata_repo: The document metadata repository.
        user: The token data of the user.

    Returns:
        DocumentMetadataRead: The restored document metadata.

    """

    restored = await metadata_repo.restore(file=file, owner=user)
    await metadata_repo.session.commit()  # before the index sync reads it
    background.add_task(
        search_index.run_sync, search_index.refresh_by_name, user.id, file
    )
    return restored


@router.delete(
    "/{file_name}", status_code=status.HTTP_204_NO_CONTENT, name="add_to_bin"
)
async def add_to_bin(
    background: BackgroundTasks,
    file_name: str,
    metadata_repository: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> None:
    """
    Adds a document to the bin for deletion.

    Args:
        file_name (str): The name of the file to be added to the bin.
        metadata_repository (DocumentMetadataRepository): The repository for managing document metadata.
        user (TokenData): The token data of the authenticated user.

    Returns:
        None: If the file is added to the bin.
    """

    await metadata_repository.delete(document=file_name, owner=user)
    await metadata_repository.session.commit()  # before the index sync reads it
    background.add_task(
        search_index.run_sync, search_index.refresh_by_name, user.id, file_name
    )


@router.get(
    "/preview/{document}",
    status_code=status.HTTP_200_OK,
    name="preview_document",
)
async def get_document_preview(
    document: Union[str, UUID],
    repository: DocumentRepository = Depends(DocumentRepository),
    metadata_repository: DocumentMetadataRepository = Depends(
        get_repository(DocumentMetadataRepository)
    ),
    user: TokenData = Depends(get_current_user),
) -> FileResponse:
    """
    Get the preview of a document.

    Args:
        document (Union[str, UUID]): The ID or name of the document.
        repository (DocumentRepository): The repository for accessing document data.
        metadata_repository (DocumentMetadataRepository): The repository for accessing document metadata.
        user (TokenData): The user token data.

    Returns:
        FileResponse: The file response containing the document preview.

    Raises:
        HTTP_404: If the document ID or name is not provided or if the document does not exist.
        HTTP_400: If the file type is not supported for preview.
    """

    if not document:
        raise http_404(msg="Enter document id or name.")
    try:
        get_document_metadata = dict(
            await metadata_repository.get(document=document, owner=user)
        )
        return await repository.preview(document=get_document_metadata)
    except TypeError as e:
        raise http_404(msg="Document does not exists.") from e
    except ValueError as e:
        raise http_400(msg="File type is not supported for preview") from e
