import os
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Union, List

from botocore.exceptions import NoCredentialsError
from sqlalchemy import select, update, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.mail_service import mail_service
from app.api.dependencies.repositories import get_key
from app.api.dependencies.s3_presign import presigned_get_url
from app.core.config import settings
from app.core.exceptions import http_404, http_500
from app.db.tables.auth.auth import User
from app.db.tables.documents.document_sharing import DocumentSharing
from app.db.repositories.auth.auth import AuthRepository
from app.db.repositories.documents.notify import NotifyRepo
from app.logs.logger import docflow_logger
from app.schemas.auth.bands import TokenData
from app.schemas.documents.document_sharing import SharingRequest


class DocumentSharingRepository:
    """
    Repository for managing document sharing.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_user_mail(self, user: TokenData):

        stmt = select(User).where(User.id == user.id)

        execute = await self.session.execute(stmt)

        return execute.scalar_one_or_none().__dict__["email"]

    @staticmethod
    async def _generate_id() -> str:
        return secrets.token_urlsafe(8)

    async def _get_saved_links(self, owner_id: str, filename: str) -> Dict[str, Any]:
        # Scoped to the owner: two users can each have a file with the same name.
        stmt = select(DocumentSharing).where(
            DocumentSharing.owner_id == owner_id, DocumentSharing.filename == filename
        )

        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update_visits(self, url_id: str, visits_left: int):
        if visits_left > 1:
            await self.session.execute(
                update(DocumentSharing)
                .where(DocumentSharing.url_id == url_id)
                .values(visits=visits_left - 1)
            )
        elif visits_left == 1:
            await self.session.execute(
                delete(DocumentSharing).where(DocumentSharing.url_id == url_id)
            )
        await self.session.commit()

    async def cleanup_expired_links(self):

        now = datetime.now(timezone.utc)

        stmt = delete(DocumentSharing).where(DocumentSharing.expires_at <= now)
        try:
            await self.session.execute(stmt)
        except Exception as e:
            raise http_500() from e

    async def get_presigned_url(
        self, doc: Dict[str, Any]
    ) -> Union[str, Dict[str, str]]:
        try:
            return await presigned_get_url(
                await get_key(s3_url=doc["s3_url"]),
                expires_in=3600,
                download_as=doc.get("name"),
            )
        except NoCredentialsError as e:
            return {"error": f"Invalid AWS Credentials: {e}"}

    async def get_shareable_link(
        self, owner_id: str, url: str, visits: int, filename: str, share_to: List[str]
    ):

        # task to clean uo the database for expired links
        await self.cleanup_expired_links()

        if existing := await self._get_saved_links(
            owner_id=owner_id, filename=filename
        ):
            return self._link_response(existing, already_shared=True)

        url_id = await self._generate_id()
        share_entry = DocumentSharing(
            url_id=url_id,
            owner_id=owner_id,
            filename=filename,
            url=url,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=3599),
            visits=visits,
            share_to=share_to,
        )
        try:
            self.session.add(share_entry)
            await self.session.commit()
            await self.session.refresh(share_entry)

            return self._link_response(share_entry, already_shared=False)
        except Exception as e:
            raise http_500() from e

    @staticmethod
    def _link_response(link: DocumentSharing, already_shared: bool) -> Dict[str, Any]:
        """Same shape whether the link is new or an existing one is handed back."""
        return {
            # Points at the UI, which signs the user in if needed and then calls
            # /doc/{url_id}/url with their token (a plain link can't carry one).
            "shareable_link": f"{settings.host_url.rstrip('/')}/?share={link.url_id}",
            "visits_left": link.visits,
            "expires_at": link.expires_at,
            "already_shared": already_shared,
        }

    async def open_shared(self, user: TokenData, url_id: str) -> Dict[str, Any]:
        """
        Check that `user` may open shared link `url_id`, count the visit, and return the
        file's presigned URL. Every refusal (unknown, expired, used up, not shared with
        this user) gets the same 404, so the answer doesn't reveal whether a link exists.
        """
        not_found = http_404(
            msg="This link doesn't exist, has expired, or isn't shared with you."
        )

        link = (
            await self.session.execute(
                select(DocumentSharing).where(
                    DocumentSharing.url_id == url_id,
                    DocumentSharing.expires_at > datetime.now(timezone.utc),
                )
            )
        ).scalar_one_or_none()
        if link is None or not link.visits or link.visits < 1:
            raise not_found

        allowed = link.owner_id == user.id
        if not allowed and link.share_to:
            allowed = (
                user.username in link.share_to
                or (await self.get_user_mail(user)) in link.share_to
            )
        if not allowed:
            raise not_found

        url, filename, visits = link.url, link.filename, link.visits
        await self.update_visits(url_id=url_id, visits_left=visits)
        return {"url": url, "filename": filename, "visits_left": visits - 1}

    async def send_mail(
        self, user: TokenData, mail_to: Union[List[str], None], link: str
    ) -> bool:
        """
        Email the link to each recipient. Best effort: the link already exists, so a
        mail problem is logged rather than failing the share. Returns True if every
        email went out.
        """
        if not mail_to:
            return True
        if not (settings.email and settings.app_pw):
            # Dev convenience, as for password reset links: without mail configured,
            # put the link where the developer can find it.
            docflow_logger.warning(
                f"Mail is not configured; share link for {', '.join(mail_to)}: {link}"
            )
            return False

        user_mail = await self.get_user_mail(user)
        subject = f"{user.username} shared a file with you on DocFlow"
        content = (
            f"{user.username} ({user_mail}) shared a file with you.\n\n"
            f"Open it here (you'll be asked to sign in): {link}\n\n"
            f"The link works for a limited number of opens and expires after an hour."
        )
        all_sent = True
        for address in mail_to:
            try:
                mail_service(mail_to=address, subject=subject, content=content)
            except Exception as e:
                docflow_logger.error(f"Could not email share link to {address}: {e}")
                all_sent = False
        return all_sent

    async def share_document(
        self,
        filename: str,
        document_key: str,
        file: Any,
        share_request: SharingRequest,
        notify: bool,
        owner: TokenData,
        notify_repo: NotifyRepo,
        auth_repo: AuthRepository,
    ) -> None:

        user_mail = await self.get_user_mail(owner)
        share_to = share_request.share_to

        # Determining extension
        _, extension = os.path.splitext(document_key)

        # Creating temp file to share; delete=False so the file exists when mail_service reads it
        temp = tempfile.NamedTemporaryFile(delete=False, suffix=extension)
        try:
            temp.write(file)
            temp.close()
            temp_path = temp.name

            subject = f"{owner.username} shared a file with you using DocFlow"
            for mails in share_to:
                content = f"""
                Hello {mails}!

                Hope you are well? {owner.username} | {user_mail} shared a file
                with you as an attachment.

                Message: {share_request.message}

                Regards,
                DocFlow
                """
                mail_service(
                    mail_to=mails, subject=subject, content=content, file_path=temp_path
                )
        finally:
            os.unlink(temp_path)

        if notify:
            return await notify_repo.notify(
                user=owner, receivers=share_to, filename=filename, auth_repo=auth_repo
            )
        return None
