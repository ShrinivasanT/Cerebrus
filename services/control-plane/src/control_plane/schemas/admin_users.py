from pydantic import BaseModel, Field, SecretStr

from control_plane.schemas.users import UserOut


class UserCreate(BaseModel):
    # Plain str like LoginRequest: a strict email validator would reject reserved domains.
    email: str = Field(min_length=3, max_length=320)
    name: str | None = Field(default=None, max_length=200)
    password: SecretStr = Field(min_length=12, max_length=1024)
    roles: list[str] = Field(default_factory=list, max_length=50)
    departments: list[str] = Field(default_factory=list, max_length=50)


class RolesSet(BaseModel):
    roles: list[str] = Field(max_length=50)


class DepartmentsSet(BaseModel):
    departments: list[str] = Field(max_length=50)


class UserPage(BaseModel):
    items: list[UserOut]
    total: int
    limit: int
    offset: int


class SourceGrantOut(BaseModel):
    source_type: str
    levels: list[str]


class UserAccessOut(BaseModel):
    """What a user can read, as the policy module computes it. Never any document data."""

    status: str
    principals: list[str]
    grants: list[SourceGrantOut]


class PasswordSet(BaseModel):
    password: SecretStr = Field(min_length=12, max_length=1024)
