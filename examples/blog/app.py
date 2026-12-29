import os
from typing import Annotated, List, Optional

from xitoapi import BaseModel, Depends, HTTPException, Request, XitoAPI
from xitosql import Database, Row


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or value == "":
        raise RuntimeError(f"Environment variable {name} is required")
    return value


def _constant_time_equals(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    diff = 0
    for i in range(len(a)):
        diff |= ord(a[i]) ^ ord(b[i])
    return diff == 0


DATABASE_URL = _require_env("DATABASE_URL")
API_TOKEN = _require_env("BLOG_API_TOKEN")
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))

app = XitoAPI()
db = Database.from_url(DATABASE_URL)


class PostCreate(BaseModel):
    title: str
    body: str
    author: str


class PostUpdate(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None
    author: Optional[str] = None


class Post(BaseModel):
    id: int
    title: str
    body: str
    author: str
    created_at: str
    updated_at: str


class PostPage(BaseModel):
    items: List[Post]
    total: int
    page: int
    page_size: int
    has_next: bool


def _row_to_post(row: Row) -> Post:
    return Post(
        id=row.get_int("id"),
        title=row.get_str("title"),
        body=row.get_str("body"),
        author=row.get_str("author"),
        created_at=row.get_str("created_at"),
        updated_at=row.get_str("updated_at"),
    )


def _validate_text(field: str, value: str, max_len: int = 0) -> str:
    cleaned = value.strip()
    if len(cleaned) == 0:
        raise HTTPException(422, f"{field} must not be empty")
    if max_len > 0 and len(cleaned) > max_len:
        raise HTTPException(422, f"{field} must be at most {max_len} characters")
    return cleaned


def require_auth(request: Request) -> str:
    header = request.headers.get("authorization")
    if header is None or not header.startswith("Bearer "):
        raise HTTPException(401, "Missing or invalid authorization token", {"www-authenticate": "Bearer"})
    provided = header[7:]
    if not _constant_time_equals(provided, API_TOKEN):
        raise HTTPException(401, "Invalid authorization token", {"www-authenticate": "Bearer"})
    return provided


AuthDep = Annotated[str, Depends(require_auth)]


@app.on_event("startup")
async def init_schema():
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            title VARCHAR(255) NOT NULL,
            body TEXT NOT NULL,
            author VARCHAR(120) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
        )
        """
    )


@app.post("/posts", status_code=201)
async def create_post(payload: PostCreate, _auth: AuthDep) -> Post:
    title = _validate_text("title", payload.title, 255)
    body = _validate_text("body", payload.body)
    author = _validate_text("author", payload.author, 120)
    async with db.transaction() as tx:
        result = await tx.execute(
            "INSERT INTO posts (title, body, author) VALUES (?, ?, ?)",
            title,
            body,
            author,
        )
        rows = await tx.fetch(
            "SELECT id, title, body, author, created_at, updated_at FROM posts WHERE id = ?",
            result.last_insert_id,
        )
        await tx.commit()
    return _row_to_post(rows[0])


@app.get("/posts")
async def list_posts(page: int = 1, page_size: int = 20) -> PostPage:
    if page < 1:
        raise HTTPException(422, "page must be at least 1")
    if page_size < 1 or page_size > 100:
        raise HTTPException(422, "page_size must be between 1 and 100")
    offset = (page - 1) * page_size
    count_rows = await db.fetch("SELECT COUNT(*) AS total FROM posts")
    total = count_rows[0].get_int("total")
    rows = await db.fetch(
        "SELECT id, title, body, author, created_at, updated_at FROM posts ORDER BY id DESC LIMIT ? OFFSET ?",
        page_size,
        offset,
    )
    items = [_row_to_post(row) for row in rows]
    return PostPage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        has_next=(offset + len(items)) < total,
    )


@app.get("/posts/{post_id}")
async def get_post(post_id: int) -> Post:
    rows = await db.fetch(
        "SELECT id, title, body, author, created_at, updated_at FROM posts WHERE id = ?",
        post_id,
    )
    if len(rows) == 0:
        raise HTTPException(404, "Post not found")
    return _row_to_post(rows[0])


@app.patch("/posts/{post_id}")
async def update_post(post_id: int, payload: PostUpdate, _auth: AuthDep) -> Post:
    if payload.title is None and payload.body is None and payload.author is None:
        raise HTTPException(422, "At least one field must be provided")
    async with db.transaction() as tx:
        existing = await tx.fetch(
            "SELECT id, title, body, author, created_at, updated_at FROM posts WHERE id = ? FOR UPDATE",
            post_id,
        )
        if len(existing) == 0:
            raise HTTPException(404, "Post not found")
        current = existing[0]
        title = _validate_text("title", payload.title, 255) if payload.title is not None else current.get_str("title")
        body = _validate_text("body", payload.body) if payload.body is not None else current.get_str("body")
        author = _validate_text("author", payload.author, 120) if payload.author is not None else current.get_str("author")
        await tx.execute(
            "UPDATE posts SET title = ?, body = ?, author = ? WHERE id = ?",
            title,
            body,
            author,
            post_id,
        )
        updated = await tx.fetch(
            "SELECT id, title, body, author, created_at, updated_at FROM posts WHERE id = ?",
            post_id,
        )
        await tx.commit()
    return _row_to_post(updated[0])


@app.put("/posts/{post_id}")
async def replace_post(post_id: int, payload: PostCreate, _auth: AuthDep) -> Post:
    title = _validate_text("title", payload.title, 255)
    body = _validate_text("body", payload.body)
    author = _validate_text("author", payload.author, 120)
    async with db.transaction() as tx:
        existing = await tx.fetch("SELECT id FROM posts WHERE id = ? FOR UPDATE", post_id)
        if len(existing) == 0:
            raise HTTPException(404, "Post not found")
        await tx.execute(
            "UPDATE posts SET title = ?, body = ?, author = ? WHERE id = ?",
            title,
            body,
            author,
            post_id,
        )
        updated = await tx.fetch(
            "SELECT id, title, body, author, created_at, updated_at FROM posts WHERE id = ?",
            post_id,
        )
        await tx.commit()
    return _row_to_post(updated[0])


@app.delete("/posts/{post_id}", status_code=204)
async def delete_post(post_id: int, _auth: AuthDep) -> None:
    async with db.transaction() as tx:
        result = await tx.execute("DELETE FROM posts WHERE id = ?", post_id)
        if result.affected_rows == 0:
            raise HTTPException(404, "Post not found")
        await tx.commit()


app.run(host=HOST, port=PORT)
