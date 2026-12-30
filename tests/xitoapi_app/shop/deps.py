import asyncio
from typing import Annotated, Optional

from shop.models import UserIn, UserOut
from xitoapi import Depends, HTTPException, Request, Response

calls = [0]


def token(request: Request, token: Optional[str] = None) -> str:
    if token is None:
        raise HTTPException(401, "no token", {"www-authenticate": "Bearer"})
    return token


async def current_user(token: Annotated[str, Depends(token)]) -> UserIn:
    await asyncio.sleep(0)
    return UserIn(name=token, password="hunter2")


Current = Annotated[UserIn, Depends(current_user)]


class Page:
    def __init__(self, size: int = 10, page: int = 1):
        self.size = size
        self.page = page


class Sort:
    def __init__(self, by: str = "name"):
        self.by = by


class SmallPage(Page):
    """A page that is small."""


class SmallerPage(SmallPage):
    def total(self) -> int:
        return self.size * self.page


class Limits:
    low: int = 1
    high: int = 5


class MoreLimits(Limits):
    name: str = "more"


def limits(limits: MoreLimits = Depends()) -> str:
    return f"{limits.low} {limits.high} {limits.name}"


def first() -> str:
    return "first"


def second() -> str:
    return "second"


class First:
    def __init__(self):
        self.name = "First"


class Second:
    def __init__(self):
        self.name = "Second"


def count() -> int:
    calls[0] += 1
    return calls[0]


def needs_int(m: int) -> int:
    raise ValueError("called with a wrong value")


def refuse() -> int:
    raise HTTPException(403)


async def maybe_user(name: Optional[str] = None) -> Optional[UserOut]:
    if name is not None:
        return UserOut(name=name)


def tag_response(response: Response) -> str:
    response.headers["x-dep"] = "from-dep"
    response.set_cookie("dep", "v1")
    return "tagged"
