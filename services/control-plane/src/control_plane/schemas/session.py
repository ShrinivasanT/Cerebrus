from typing import Literal

from pydantic import BaseModel

from control_plane.schemas.users import UserOut


class SessionOut(BaseModel):
    """Browser session response: the refresh token travels only in the httpOnly cookie."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut
