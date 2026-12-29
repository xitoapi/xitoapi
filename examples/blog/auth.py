from xitoapi import Depends, HTTPException, Request
from xitosql import Database

from db import db


class CurrentAuthor:
    id: int
    username: str
    display_name: str

    def __init__(self, id: int, username: str, display_name: str):
        self.id = id
        self.username = username
        self.display_name = display_name


def get_db() -> Database:
    return db


def generate_token() -> str:
    with open("/dev/urandom", "rb") as stream:
        return stream.read(24).hex()


async def get_current_author(
    request: Request,
    database: Database = Depends(get_db),
) -> CurrentAuthor:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(
            401,
            "Missing or invalid Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = header[7:].strip()
    if not token:
        raise HTTPException(
            401,
            "Empty bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    rows = await database.fetch(
        "SELECT id, username, display_name FROM authors WHERE api_token = ? LIMIT 1",
        token,
    )
    if not rows:
        raise HTTPException(
            401,
            "Invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    row = rows[0]
    return CurrentAuthor(
        row.get_int("id"),
        row.get_str("username"),
        row.get_str("display_name"),
    )
