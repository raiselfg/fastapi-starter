from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

PasswordField = Annotated[str, Field(min_length=6, max_length=128)]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    password: PasswordField


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: PasswordField
    new_password: PasswordField
