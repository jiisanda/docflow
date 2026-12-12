from typing import Any, Coroutine

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth_utils import (
    get_hashed_password,
    verify_password,
    create_access_token,
    create_refresh_token,
    password_reset_token_matches,
    read_password_reset_token,
)
from app.core.exceptions import http_400, http_403
from app.db.tables.auth.auth import User
from app.schemas.auth.bands import TokenData, UserOut, UserAuth

INVALID_RESET_LINK = "This reset link is invalid or has expired. Request a new one."


class AuthRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _check_user_or_none(
        self, userdata: UserAuth
    ) -> Coroutine[Any, Any, Any | None]:
        stmt = select(User).where(
            or_(User.username == userdata.username, User.email == userdata.email)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user(self, field: str, detail: str):
        stmt = ""
        if field == "username":
            stmt = select(User).where(User.username == detail)
        elif field == "email":
            stmt = select(User).where(User.email == detail)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def signup(self, userdata: UserAuth) -> UserOut:
        # Checking if the user already exists
        if await self._check_user_or_none(userdata) is not None:
            raise http_400(msg="User with details already exists")

        # hashing the password
        hashed_password = get_hashed_password(password=userdata.password)
        userdata.password = hashed_password

        new_user = User(**userdata.model_dump())

        self.session.add(new_user)
        await self.session.commit()
        await self.session.refresh(new_user)

        return new_user

    async def login(self, ipdata):
        user = await self.get_user(field="username", detail=ipdata.username)
        if user is None:
            raise http_403(msg="Recheck the credentials")
        user = user.__dict__
        hashed_password = user.get("password")
        if not verify_password(
            password=ipdata.password, hashed_password=hashed_password
        ):
            raise http_403("Incorrect Password")

        return {
            "token_type": "bearer",
            "access_token": create_access_token(
                subject={"id": user.get("id"), "username": user.get("username")}
            ),
            "refresh_token": create_refresh_token(
                subject={"id": user.get("id"), "username": user.get("username")}
            ),
        }

    async def _set_password(self, user: User, new_password: str) -> None:
        user.password = get_hashed_password(password=new_password)
        await self.session.commit()

    async def change_password(
        self, user: TokenData, current_password: str, new_password: str
    ) -> None:
        db_user = await self.get_user(field="username", detail=user.username)
        if db_user is None or not verify_password(
            password=current_password, hashed_password=db_user.password
        ):
            raise http_403(msg="Current password is incorrect.")
        await self._set_password(db_user, new_password)

    async def reset_password(self, token: str, new_password: str) -> None:
        claims = read_password_reset_token(token)
        if claims is None:
            raise http_400(msg=INVALID_RESET_LINK)
        user_id, fingerprint = claims

        db_user = (
            await self.session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        # A changed password means this link was already used (or superseded).
        if db_user is None or not password_reset_token_matches(
            fingerprint, db_user.password
        ):
            raise http_400(msg=INVALID_RESET_LINK)
        await self._set_password(db_user, new_password)
