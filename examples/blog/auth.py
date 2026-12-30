from xitoapi import HTTPException, Request
from xitosql import Database

from db import db
from tables import Author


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


async def get_current_author(request: Request) -> CurrentAuthor:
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
    author = await Author.query().where("api_token", token).first()
    if author is None:
        raise HTTPException(
            401,
            "Invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return CurrentAuthor(author.id, author.username, author.display_name)
