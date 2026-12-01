from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


Code = Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")]
Prefix = Annotated[str, Field(pattern=r"^([A-Z0-9][A-Z0-9_-]{0,31})?$")]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Sample(StrictRecord):
    code: Code
    bin_slot: Code
    grams: int = Field(ge=1, le=5000)


class Stock(StrictRecord):
    action: Literal["stock"]
    sample: Sample


class Retire(StrictRecord):
    action: Literal["retire"]
    code: Code


class Lookup(StrictRecord):
    action: Literal["lookup"]
    prefix: Prefix
    limit: int = Field(ge=1, le=50)


Action = Annotated[Stock | Retire | Lookup, Field(discriminator="action")]


class Payload(StrictRecord):
    actions: list[Action] = Field(min_length=1, max_length=150)
