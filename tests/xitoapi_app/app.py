"""An app that uses all of XitoAPI. The tests run it compiled and on FastAPI."""
import sys
from typing import Annotated, Dict, List, Optional

from shop import deps
from shop.models import Item, Order, Secret, UserIn, UserOut
from xitoapi import (BaseModel, Depends, HTMLResponse, HTTPException, JSONResponse, PlainTextResponse,
                     Query, RedirectResponse, Request, Response, XitoAPI)

app = XitoAPI()
started: List[str] = []


@app.on_event("startup")
async def load():
    started.append("async")


@app.on_event("startup")
def connect():
    started.append("sync")


@app.get("/started")
def show_started() -> List[str]:
    return started


@app.get("/values/{i}/{f}/{b}/{s}")
def path_values(i: int, f: float, b: bool, s: str, request: Request):
    return JSONResponse({"i": str(i), "f": str(f), "b": str(b), "s": s, "raw": request.path_params["s"]})


@app.get("/query")
async def query_values(s: str, i: int = 5, f: float = 1.0, b: bool = False, o: Optional[int] = None,
                       accent: Annotated[Optional[str], Query(alias="é")] = None,
                       tags: Annotated[List[int], Query(alias="tag")] = [7],
                       more: Optional[List[str]] = Query(None), last: "int | None" = Query(default=3)) -> str:
    return f"{s} {i} {f} {b} {o} {accent} {tags} {more} {last}"


@app.get("/required")
def required(tag: Annotated[List[float], Query()], n: Annotated[int, Query(alias="the-n")]) -> List[float]:
    return tag


class Everything(BaseModel):
    i: int
    f: float
    b: bool
    s: str
    o: Optional[int] = None
    items: List[int] = []
    names: Dict[str, float] = {}
    ids: Dict[int, "Item"] = {}
    part: Optional[Item] = None


@app.post("/everything", status_code=201)
async def everything(value: Everything) -> Everything:
    return value


@app.post("/list")
def read_list(value: List[Item]) -> Dict[str, Item]:
    return {item.name: item for item in value}


@app.post("/dict/{n}")
def read_dict(value: Dict[str, Optional[int]], n: int, q: int) -> List[Optional[int]]:
    return list(value.values())


@app.post("/optional")
def read_optional(value: Optional[Item] = None) -> Optional[Item]:
    if value is None:
        return
    return value


@app.post("/default")
def read_default(value: Item = Item(name="default", price=1)) -> Item:
    value.tags.append("seen")
    return value


@app.post("/users")
def create_user(user: UserIn) -> UserOut:
    return user


@app.post("/users/all")
def create_users(user: UserIn) -> List[UserOut]:
    return [user, user]


@app.post("/users/wrapped", response_model=Dict[str, UserOut])
def create_wrapped(user: UserIn):
    return {"user": user}


@app.get("/secret", response_model=UserOut)
def secret() -> Secret:
    return Secret(name="a", password="hunter2", key="k")


@app.post("/order")
def order(order: Order) -> Order:
    order.items[0].tags.append(order.label())
    return order


@app.get("/tags")
def tags() -> List[str]:
    item = Item(name="x", price=2.5)
    item.tags.append("mine")
    return item.tags


@app.get("/me")
async def me(user: deps.Current, page: Annotated[deps.Page, Depends()], again: deps.Current) -> UserOut:
    if user is not again:
        raise HTTPException(500, "called twice")
    if page.size > 50:
        raise HTTPException(400, {"size": page.size, "max": 50}, headers={"x-reason": "size"})
    return user


@app.get("/counts")
def counts(a: Annotated[int, Depends(deps.count)], b: Annotated[int, Depends(deps.count)],
           c: Annotated[int, Depends(deps.count, use_cache=False)],
           d: Annotated[int, Depends(deps.count)]) -> List[int]:
    return [b - a, c - a, d - a]


@app.get("/same-signature")
def same_signature(a: str = Depends(deps.first), b: str = Depends(deps.second), again: str = Depends(deps.first),
                   c: deps.First = Depends(), d: deps.Second = Depends()) -> List[str]:
    return [a, b, again, c.name, d.name]


@app.get("/errors/{n}")
def many_errors(q: int, x: Annotated[int, Depends(deps.needs_int)], n: int,
                y: Annotated[int, Depends(deps.needs_int)]) -> int:
    return 1


@app.post("/order-of-errors")
def body_before_dependency(item: Item, x: Annotated[int, Depends(deps.refuse)]) -> int:
    return 1


@app.get("/maybe")
def maybe(user: Annotated[Optional[UserOut], Depends(deps.maybe_user)]) -> bool:
    return user is None


@app.get("/classes")
def classes(a: Annotated[deps.Page, Depends(deps.Page)], b: Annotated[deps.Sort, Depends(deps.Sort)]) -> str:
    return f"{a.size} {b.by}"


@app.get("/inherited")
def inherited(a: deps.SmallPage = Depends(), b: deps.SmallerPage = Depends(), c: deps.Limits = Depends(),
              d: str = Depends(deps.limits)) -> str:
    return f"{a.size} {a.page} {b.total()} {c.low} {c.high} {d}"


@app.get("/text")
def text():
    return PlainTextResponse("é", headers={"x-a": "b"})


@app.get("/html")
def html() -> HTMLResponse:
    return HTMLResponse("<p>")


@app.get("/away")
async def away():
    return RedirectResponse("/text", status_code=303)


@app.get("/nothing")
def nothing():
    pass


@app.post("/gone", status_code=204)
def gone() -> None:
    pass


@app.get("/unchanged", status_code=304)
def unchanged() -> None:
    pass


@app.get("/explicit-empty")
def explicit_empty() -> Response:
    return Response(status_code=204, headers={"Content-Type": "text/plain", "X-Custom": "yes"})


@app.get("/explicit-unchanged")
def explicit_unchanged() -> Response:
    return Response(status_code=304, headers={"Content-Type": "application/vnd.test", "ETag": "123"})


@app.get("/plain-dict")
def plain_dict():
    return {"é": [1.5, 1e20, 1e-7, 100.0]}


@app.get("/numbers")
def numbers() -> List[float]:
    return [1.5, 1e20, 1e-7, 100.0, 1e16, 123456789012345680.0, float("nan"), float("inf"), -0.0]


@app.get("/mismatch", response_model=int)
def mismatch():
    return "x"


@app.get("/converted", response_model=List[int])
def converted():
    return ["1", "2"]


@app.get("/crash")
def crash() -> int:
    raise ValueError("no")


@app.get("/teapot")
def teapot():
    raise HTTPException(418)


@app.get("/empty-error")
def empty_error():
    raise HTTPException(status_code=304)


@app.get("/slash/")
def slash() -> int:
    return 1


@app.get("/files/{name:path}")
def files(name: str) -> str:
    return name


@app.get("/two")
def two_get() -> str:
    return "get"


@app.post("/two")
def two_post() -> str:
    return "post"


@app.put("/things/{n}")
def put_thing(n: int, user: UserIn) -> UserOut:
    return user


@app.patch("/things/{n}", status_code=202)
async def patch_thing(n: int, names: List[str], q: Optional[str] = None) -> Dict[str, int]:
    return {name: n for name in names}


@app.delete("/things/{n}", status_code=204)
def delete_thing(n: int):
    pass


@app.delete("/things", response_model=List[UserOut])
def delete_things(users: List[UserIn]):
    return users


@app.get("/with-headers")
def with_headers(response: Response, tag: str = Depends(deps.tag_response)) -> Dict[str, str]:
    response.headers["X-Custom"] = "abc"
    response.set_cookie("session", "123", httponly=True)
    return {"tag": tag}


@app.post("/with-body-headers", status_code=201)
def with_body_headers(user: UserIn, response: Response) -> UserOut:
    response.headers["x-user"] = user.name
    response.status_code = 200
    return user


@app.get("/response-direct")
def response_direct(response: Response):
    response.headers["x-ignored"] = "nope"
    return JSONResponse({"direct": True}, headers={"x-direct": "yes"})


@app.get("/response-error")
def response_error(response: Response):
    response.headers["x-ignored"] = "nope"
    raise HTTPException(400, "bad")


@app.get("/delete-cookie")
def remove_cookie(response: Response) -> Dict[str, bool]:
    response.delete_cookie("session")
    return {"cleared": True}


if __name__ == "__main__":
    app.run(port=int(sys.argv[1]), workers=int(sys.argv[2]))
