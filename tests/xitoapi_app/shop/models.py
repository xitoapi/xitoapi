from __future__ import annotations

from typing import List, Optional

from xitoapi import BaseModel


class Named(BaseModel):
    name: str


class Item(Named):
    """Something to sell."""
    price: float = 0  # in euros
    tags: List[str] = []


class UserOut(Named):
    email: Optional[str] = None


class UserIn(UserOut):
    password: str


class Secret(UserIn): key: str


class Order(BaseModel):
    items: List[Item]
    buyer: Optional[UserOut] = UserOut(name="nobody")

    def label(self) -> str:
        return f"{len(self.items)} for {self.buyer.name}"
