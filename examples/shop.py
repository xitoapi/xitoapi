"""A small shop API on XitoAPI. `python examples/shop.py` serves it with FastAPI and reloads
after each edit; `xito build examples/shop.py && build/shop` serves it as a native binary."""
from typing import Annotated, Dict, List, Optional

from xitoapi import BaseModel, Depends, HTTPException, XitoAPI

app = XitoAPI()


class UserBase(BaseModel):
    name: str


class UserIn(UserBase):
    password: str


class Item(BaseModel):
    name: str
    price: float
    tags: List[str] = []


class Shop:
    items: Dict[int, Item]

    def __init__(self):
        self.items = {}


shop = Shop()


def get_shop() -> Shop:
    return shop


ShopDep = Annotated[Shop, Depends(get_shop)]


@app.on_event("startup")
async def stock():
    shop.items[1] = Item(name="Tea", price=2.5)


@app.post("/users", status_code=201)
async def create_user(user: UserIn) -> UserBase:
    return user  # answers with the name only


@app.get("/items")
async def list_items(shop: ShopDep, tag: Optional[str] = None) -> List[Item]:
    return [item for item in shop.items.values() if tag is None or tag in item.tags]


@app.get("/items/{item_id}")
async def read_item(item_id: int, shop: ShopDep) -> Item:
    if item_id not in shop.items:
        raise HTTPException(404, "No such item")
    return shop.items[item_id]


@app.post("/items", status_code=201)
async def create_item(item: Item, shop: ShopDep) -> Item:
    shop.items[len(shop.items) + 1] = item
    return item


app.run(port=8000)
