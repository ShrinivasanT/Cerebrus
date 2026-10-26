from pydantic import BaseModel, Field

LEVEL_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
# Seeded by control migration 0001; policies and sources rely on them.
BUILT_IN_LEVELS = frozenset({"public", "internal", "confidential", "restricted"})


class LevelOut(BaseModel):
    name: str
    rank: int


class LevelCreate(BaseModel):
    name: str = Field(pattern=LEVEL_NAME_PATTERN)
    rank: int = Field(ge=0)
