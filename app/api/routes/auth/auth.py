from fastapi import APIRouter, BackgroundTasks, status, Depends
from fastapi.security import OAuth2PasswordRequestForm

from app.api.dependencies.auth_utils import (
    PASSWORD_RESET_TTL,
    create_password_reset_token,
    get_current_user,
)
from app.api.dependencies.mail_service import mail_service
from app.core.config import settings
from app.logs.logger import docflow_logger
from app.api.dependencies.repositories import get_repository
from app.schemas.auth.bands import (
    PasswordChange,
    PasswordForgot,
    PasswordReset,
    TokenData,
    UserAuth,
    UserOut,
)
from app.db.repositories.auth.auth import AuthRepository

router = APIRouter(tags=["User Auth"])


@router.post(
    "/signup",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    name="signup",
    summary="Create new user",
)
async def signup(
    data: UserAuth, repository: AuthRepository = Depends(get_repository(AuthRepository))
):

    return await repository.signup(userdata=data)


@router.post(
    "/login",
    status_code=status.HTTP_200_OK,
    name="login",
    summary="Create access and refresh tokens for user",
)
async def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    repository: AuthRepository = Depends(get_repository(AuthRepository)),
):

    return await repository.login(ipdata=form_data)


@router.get(
    "/me",
    status_code=status.HTTP_200_OK,
    response_model=TokenData,
    name="get_user_data",
    summary="Get details of currently logged in user",
)
async def get_me(user: TokenData = Depends(get_current_user)):

    return user


@router.post(
    "/password/change",
    status_code=status.HTTP_204_NO_CONTENT,
    name="change_password",
    summary="Change the logged-in user's password",
)
async def change_password(
    data: PasswordChange,
    user: TokenData = Depends(get_current_user),
    repository: AuthRepository = Depends(get_repository(AuthRepository)),
) -> None:
    await repository.change_password(
        user=user,
        current_password=data.current_password,
        new_password=data.new_password,
    )


def _send_reset_link(email: str, username: str, link: str) -> None:
    minutes = int(PASSWORD_RESET_TTL.total_seconds() // 60)
    if not (settings.email and settings.app_pw):
        # Dev convenience: without mail configured, the link would be unusable.
        docflow_logger.warning(
            f"Mail is not configured; password reset link for {username}: {link}"
        )
        return
    try:
        mail_service(
            mail_to=email,
            subject="Reset your DocFlow password",
            content=(
                f"Hi {username},\n\n"
                f"Someone asked to reset your DocFlow password. If it was you, open this "
                f"link within {minutes} minutes:\n\n{link}\n\n"
                f"If it wasn't you, ignore this email; your password stays the same."
            ),
        )
    except Exception as e:  # runs after the response; log, don't raise
        docflow_logger.error(f"Could not send password reset email to {email}: {e}")


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    name="forgot_password",
    summary="Email a password reset link",
)
async def forgot_password(
    data: PasswordForgot,
    background: BackgroundTasks,
    repository: AuthRepository = Depends(get_repository(AuthRepository)),
):
    user = await repository.get_user(field="email", detail=data.email)
    if user is not None:
        token = create_password_reset_token(user.id, user.password)
        link = f"{settings.host_url.rstrip('/')}/?reset={token}"
        background.add_task(_send_reset_link, user.email, user.username, link)
    # Same answer either way, so this can't be used to find out who has an account.
    return {"message": "If that email has an account, a reset link is on its way."}


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    name="reset_password",
    summary="Set a new password using a reset link's token",
)
async def reset_password(
    data: PasswordReset,
    repository: AuthRepository = Depends(get_repository(AuthRepository)),
) -> None:
    await repository.reset_password(token=data.token, new_password=data.new_password)
