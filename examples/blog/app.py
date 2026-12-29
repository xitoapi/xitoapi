import os
from typing import Annotated, Dict, List, Optional

from xitoapi import Depends, HTTPException, XitoAPI
from xitosql import Database, MySQLError

from auth import CurrentAuthor, generate_token, get_current_author, get_db
from db import ensure_schema
from models import (
    AuthorCreate,
    AuthorCreated,
    AuthorOut,
    AuthorSummary,
    CommentCreate,
    CommentList,
    CommentOut,
    HealthOut,
    PostCreate,
    PostDetail,
    PostList,
    PostSummary,
    PostUpdate,
)

app = XitoAPI()

DBDep = Annotated[Database, Depends(get_db)]
AuthorDep = Annotated[CurrentAuthor, Depends(get_current_author)]


class Pagination:
    page: int
    per_page: int
    offset: int

    def __init__(self, page: int = 1, per_page: int = 20):
        if page < 1:
            raise HTTPException(422, "page must be >= 1")
        if per_page < 1 or per_page > 100:
            raise HTTPException(422, "per_page must be between 1 and 100")
        self.page = page
        self.per_page = per_page
        self.offset = (page - 1) * per_page


PaginationDep = Annotated[Pagination, Depends()]


def _clean_tags(raw_tags: List[str]) -> List[str]:
    seen: Dict[str, bool] = {}
    cleaned: List[str] = []
    for raw in raw_tags:
        name = raw.strip().lower()
        if not name:
            continue
        if len(name) > 64:
            raise HTTPException(422, "Tag names must be 64 characters or fewer")
        if name not in seen:
            seen[name] = True
            cleaned.append(name)
    return cleaned


def _total_pages(total: int, per_page: int) -> int:
    if total == 0:
        return 0
    return (total + per_page - 1) // per_page


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _sync_post_tags(tx, post_id: int, tags: List[str]) -> None:
    await tx.execute("DELETE FROM post_tags WHERE post_id = ?", post_id)
    for tag_name in tags:
        await tx.execute("INSERT IGNORE INTO tags (name) VALUES (?)", tag_name)
        tag_rows = await tx.fetch("SELECT id FROM tags WHERE name = ?", tag_name)
        if tag_rows:
            await tx.execute(
                "INSERT IGNORE INTO post_tags (post_id, tag_id) VALUES (?, ?)",
                post_id,
                tag_rows[0].get_int("id"),
            )


async def _load_tags_for_posts(database: Database, post_ids: List[int]) -> Dict[int, List[str]]:
    result: Dict[int, List[str]] = {pid: [] for pid in post_ids}
    if not post_ids:
        return result
    rows = await database.fetch(
        """
        SELECT pt.post_id AS post_id, t.name AS tag_name
        FROM post_tags pt
        INNER JOIN tags t ON t.id = pt.tag_id
        WHERE pt.post_id IN (?)
        ORDER BY t.name ASC
        """,
        post_ids,
    )
    for row in rows:
        pid = row.get_int("post_id")
        if pid in result:
            result[pid].append(row.get_str("tag_name"))
    return result


async def _fetch_post_detail(database: Database, post_id: int) -> PostDetail:
    rows = await database.fetch(
        """
        SELECT
            p.id AS post_id,
            p.slug AS slug,
            p.title AS title,
            p.body AS body,
            p.published AS published,
            p.published_at AS published_at,
            p.created_at AS post_created_at,
            p.updated_at AS post_updated_at,
            a.id AS author_id,
            a.username AS author_username,
            a.display_name AS author_display_name
        FROM posts p
        INNER JOIN authors a ON a.id = p.author_id
        WHERE p.id = ?
        LIMIT 1
        """,
        post_id,
    )
    if not rows:
        raise HTTPException(404, "Post not found")
    row = rows[0]
    tags_map = await _load_tags_for_posts(database, [post_id])
    comment_rows = await database.fetch(
        """
        SELECT
            c.id AS comment_id,
            c.post_id AS post_id,
            c.body AS body,
            c.created_at AS comment_created_at,
            a.id AS author_id,
            a.username AS author_username,
            a.display_name AS author_display_name
        FROM comments c
        INNER JOIN authors a ON a.id = c.author_id
        WHERE c.post_id = ?
        ORDER BY c.created_at ASC, c.id ASC
        """,
        post_id,
    )
    comments = [
        CommentOut(
            id=c.get_int("comment_id"),
            post_id=c.get_int("post_id"),
            author=AuthorSummary(
                id=c.get_int("author_id"),
                username=c.get_str("author_username"),
                display_name=c.get_str("author_display_name"),
            ),
            body=c.get_str("body"),
            created_at=c.get_str("comment_created_at"),
        )
        for c in comment_rows
    ]
    return PostDetail(
        id=row.get_int("post_id"),
        slug=row.get_str("slug"),
        title=row.get_str("title"),
        body=row.get_str("body"),
        published=row.get_bool("published"),
        published_at=None if row.is_null("published_at") else row.get_str("published_at"),
        created_at=row.get_str("post_created_at"),
        updated_at=row.get_str("post_updated_at"),
        author=AuthorSummary(
            id=row.get_int("author_id"),
            username=row.get_str("author_username"),
            display_name=row.get_str("author_display_name"),
        ),
        tags=tags_map.get(post_id, []),
        comments=comments,
    )


@app.on_event("startup")
async def startup() -> None:
    await ensure_schema()


@app.get("/health")
async def health(database: DBDep) -> HealthOut:
    await database.fetch("SELECT 1 AS ok")
    return HealthOut(status="ok", database="connected")


@app.post("/authors", status_code=201)
async def create_author(payload: AuthorCreate, database: DBDep) -> AuthorCreated:
    username = payload.username.strip()
    display_name = payload.display_name.strip()
    if not username or not display_name:
        raise HTTPException(422, "username and display_name must not be empty")
    token = generate_token()
    try:
        if payload.bio is None:
            res = await database.execute(
                "INSERT INTO authors (username, display_name, bio, api_token) VALUES (?, ?, NULL, ?)",
                username,
                display_name,
                token,
            )
        else:
            res = await database.execute(
                "INSERT INTO authors (username, display_name, bio, api_token) VALUES (?, ?, ?, ?)",
                username,
                display_name,
                payload.bio.__val__(),
                token,
            )
    except MySQLError as err:
        if err.code == 1062:
            raise HTTPException(409, "Username already exists")
        raise HTTPException(500, "Database error")
    rows = await database.fetch(
        "SELECT id, username, display_name, bio, created_at FROM authors WHERE id = ?",
        res.last_insert_id,
    )
    row = rows[0]
    return AuthorCreated(
        id=row.get_int("id"),
        username=row.get_str("username"),
        display_name=row.get_str("display_name"),
        bio=None if row.is_null("bio") else row.get_str("bio"),
        api_token=token,
        created_at=row.get_str("created_at"),
    )


@app.get("/authors")
async def list_authors(database: DBDep) -> List[AuthorOut]:
    rows = await database.fetch(
        """
        SELECT
            a.id AS author_id,
            a.username AS username,
            a.display_name AS display_name,
            a.bio AS bio,
            a.created_at AS created_at,
            COUNT(p.id) AS post_count
        FROM authors a
        LEFT JOIN posts p ON p.author_id = a.id
        GROUP BY a.id
        ORDER BY a.id ASC
        """
    )
    return [
        AuthorOut(
            id=row.get_int("author_id"),
            username=row.get_str("username"),
            display_name=row.get_str("display_name"),
            bio=None if row.is_null("bio") else row.get_str("bio"),
            post_count=row.get_int("post_count"),
            created_at=row.get_str("created_at"),
        )
        for row in rows
    ]


@app.get("/authors/{author_id}")
async def get_author(author_id: int, database: DBDep) -> AuthorOut:
    rows = await database.fetch(
        """
        SELECT
            a.id AS author_id,
            a.username AS username,
            a.display_name AS display_name,
            a.bio AS bio,
            a.created_at AS created_at,
            COUNT(p.id) AS post_count
        FROM authors a
        LEFT JOIN posts p ON p.author_id = a.id
        WHERE a.id = ?
        GROUP BY a.id
        """,
        author_id,
    )
    if not rows:
        raise HTTPException(404, "Author not found")
    row = rows[0]
    return AuthorOut(
        id=row.get_int("author_id"),
        username=row.get_str("username"),
        display_name=row.get_str("display_name"),
        bio=None if row.is_null("bio") else row.get_str("bio"),
        post_count=row.get_int("post_count"),
        created_at=row.get_str("created_at"),
    )


@app.post("/posts", status_code=201)
async def create_post(payload: PostCreate, author: AuthorDep, database: DBDep) -> PostDetail:
    slug = payload.slug.strip()
    title = payload.title.strip()
    body = payload.body.strip()
    if not slug or not title or not body:
        raise HTTPException(422, "slug, title, and body must not be empty")
    tags = _clean_tags(payload.tags)
    post_id = 0
    try:
        async with database.transaction() as tx:
            if payload.published:
                res = await tx.execute(
                    """
                    INSERT INTO posts (author_id, slug, title, body, published, published_at)
                    VALUES (?, ?, ?, ?, 1, NOW())
                    """,
                    author.id,
                    slug,
                    title,
                    body,
                )
            else:
                res = await tx.execute(
                    """
                    INSERT INTO posts (author_id, slug, title, body, published, published_at)
                    VALUES (?, ?, ?, ?, 0, NULL)
                    """,
                    author.id,
                    slug,
                    title,
                    body,
                )
            post_id = res.last_insert_id
            await _sync_post_tags(tx, post_id, tags)
            await tx.commit()
    except MySQLError as err:
        if err.code == 1062:
            raise HTTPException(409, "A post with that slug already exists")
        raise HTTPException(500, "Database error")
    return await _fetch_post_detail(database, post_id)


@app.get("/posts")
async def list_posts(
    paging: PaginationDep,
    database: DBDep,
    author_id: Optional[int] = None,
    published: Optional[bool] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
) -> PostList:
    has_author = 1 if author_id is not None else 0
    author_val = author_id.__val__() if author_id is not None else 0

    has_published = 1 if published is not None else 0
    published_val = 1 if (published is not None and published.__val__()) else 0

    has_tag = 1 if (tag is not None and len(tag.__val__().strip()) > 0) else 0
    tag_val = tag.__val__().strip().lower() if has_tag == 1 else ""

    has_q = 1 if (q is not None and len(q.__val__().strip()) > 0) else 0
    q_pattern = f"%{_escape_like(q.__val__().strip())}%" if has_q == 1 else "%"

    count_rows = await database.fetch(
        """
        SELECT COUNT(DISTINCT p.id) AS total
        FROM posts p
        LEFT JOIN post_tags pt ON pt.post_id = p.id
        LEFT JOIN tags t ON t.id = pt.tag_id
        WHERE (? = 0 OR p.author_id = ?)
          AND (? = 0 OR p.published = ?)
          AND (? = 0 OR t.name = ?)
          AND (? = 0 OR p.title LIKE ? OR p.body LIKE ?)
        """,
        has_author,
        author_val,
        has_published,
        published_val,
        has_tag,
        tag_val,
        has_q,
        q_pattern,
        q_pattern,
    )
    total = count_rows[0].get_int("total")

    rows = await database.fetch(
        """
        SELECT
            p.id AS post_id,
            p.slug AS slug,
            p.title AS title,
            p.published AS published,
            p.published_at AS published_at,
            p.created_at AS post_created_at,
            p.updated_at AS post_updated_at,
            a.id AS author_id,
            a.username AS author_username,
            a.display_name AS author_display_name,
            (SELECT COUNT(*) FROM comments c WHERE c.post_id = p.id) AS comment_count
        FROM posts p
        INNER JOIN authors a ON a.id = p.author_id
        LEFT JOIN post_tags pt ON pt.post_id = p.id
        LEFT JOIN tags t ON t.id = pt.tag_id
        WHERE (? = 0 OR p.author_id = ?)
          AND (? = 0 OR p.published = ?)
          AND (? = 0 OR t.name = ?)
          AND (? = 0 OR p.title LIKE ? OR p.body LIKE ?)
        GROUP BY p.id
        ORDER BY p.created_at DESC, p.id DESC
        LIMIT ? OFFSET ?
        """,
        has_author,
        author_val,
        has_published,
        published_val,
        has_tag,
        tag_val,
        has_q,
        q_pattern,
        q_pattern,
        paging.per_page,
        paging.offset,
    )
    post_ids = [row.get_int("post_id") for row in rows]
    tags_map = await _load_tags_for_posts(database, post_ids)
    items = [
        PostSummary(
            id=row.get_int("post_id"),
            slug=row.get_str("slug"),
            title=row.get_str("title"),
            published=row.get_bool("published"),
            published_at=None if row.is_null("published_at") else row.get_str("published_at"),
            created_at=row.get_str("post_created_at"),
            updated_at=row.get_str("post_updated_at"),
            author=AuthorSummary(
                id=row.get_int("author_id"),
                username=row.get_str("author_username"),
                display_name=row.get_str("author_display_name"),
            ),
            tags=tags_map.get(row.get_int("post_id"), []),
            comment_count=row.get_int("comment_count"),
        )
        for row in rows
    ]
    return PostList(
        items=items,
        total=total,
        page=paging.page,
        per_page=paging.per_page,
        pages=_total_pages(total, paging.per_page),
    )


@app.get("/posts/{post_id}")
async def read_post(post_id: int, database: DBDep) -> PostDetail:
    return await _fetch_post_detail(database, post_id)


@app.patch("/posts/{post_id}")
async def update_post(
    post_id: int,
    payload: PostUpdate,
    author: AuthorDep,
    database: DBDep,
) -> PostDetail:
    new_tags = _clean_tags(payload.tags.__val__()) if payload.tags is not None else []
    replace_tags = payload.tags is not None

    try:
        async with database.transaction() as tx:
            existing_rows = await tx.fetch(
                "SELECT id, author_id, slug, title, body, published FROM posts WHERE id = ? LIMIT 1 FOR UPDATE",
                post_id,
            )
            if not existing_rows:
                raise HTTPException(404, "Post not found")
            existing = existing_rows[0]
            if existing.get_int("author_id") != author.id:
                raise HTTPException(403, "Only the post author can edit this post")

            new_slug = payload.slug.__val__().strip() if payload.slug is not None else existing.get_str("slug")
            new_title = payload.title.__val__().strip() if payload.title is not None else existing.get_str("title")
            new_body = payload.body.__val__().strip() if payload.body is not None else existing.get_str("body")
            if not new_slug or not new_title or not new_body:
                raise HTTPException(422, "slug, title, and body must not be empty")

            was_published = existing.get_bool("published")
            new_published = payload.published.__val__() if payload.published is not None else was_published

            if new_published and not was_published:
                await tx.execute(
                    """
                    UPDATE posts
                    SET slug = ?, title = ?, body = ?, published = 1, published_at = NOW()
                    WHERE id = ?
                    """,
                    new_slug,
                    new_title,
                    new_body,
                    post_id,
                )
            elif not new_published and was_published:
                await tx.execute(
                    """
                    UPDATE posts
                    SET slug = ?, title = ?, body = ?, published = 0, published_at = NULL
                    WHERE id = ?
                    """,
                    new_slug,
                    new_title,
                    new_body,
                    post_id,
                )
            else:
                await tx.execute(
                    """
                    UPDATE posts
                    SET slug = ?, title = ?, body = ?
                    WHERE id = ?
                    """,
                    new_slug,
                    new_title,
                    new_body,
                    post_id,
                )
            if replace_tags:
                await _sync_post_tags(tx, post_id, new_tags)
            await tx.commit()
    except MySQLError as err:
        if err.code == 1062:
            raise HTTPException(409, "A post with that slug already exists")
        raise HTTPException(500, "Database error")
    return await _fetch_post_detail(database, post_id)


@app.delete("/posts/{post_id}", status_code=204)
async def delete_post(post_id: int, author: AuthorDep, database: DBDep) -> None:
    rows = await database.fetch("SELECT author_id FROM posts WHERE id = ? LIMIT 1", post_id)
    if not rows:
        raise HTTPException(404, "Post not found")
    if rows[0].get_int("author_id") != author.id:
        raise HTTPException(403, "Only the post author can delete this post")
    await database.execute("DELETE FROM posts WHERE id = ?", post_id)


@app.post("/posts/{post_id}/comments", status_code=201)
async def create_comment(
    post_id: int,
    payload: CommentCreate,
    author: AuthorDep,
    database: DBDep,
) -> CommentOut:
    body = payload.body.strip()
    if not body:
        raise HTTPException(422, "Comment body must not be empty")
    try:
        res = await database.execute(
            "INSERT INTO comments (post_id, author_id, body) VALUES (?, ?, ?)",
            post_id,
            author.id,
            body,
        )
    except MySQLError as err:
        if err.code == 1452:
            raise HTTPException(404, "Post not found")
        raise HTTPException(500, "Database error")
    rows = await database.fetch(
        "SELECT id, post_id, body, created_at FROM comments WHERE id = ?",
        res.last_insert_id,
    )
    row = rows[0]
    return CommentOut(
        id=row.get_int("id"),
        post_id=row.get_int("post_id"),
        author=AuthorSummary(
            id=author.id,
            username=author.username,
            display_name=author.display_name,
        ),
        body=row.get_str("body"),
        created_at=row.get_str("created_at"),
    )


@app.get("/posts/{post_id}/comments")
async def list_comments(
    post_id: int,
    paging: PaginationDep,
    database: DBDep,
) -> CommentList:
    post_rows = await database.fetch("SELECT id FROM posts WHERE id = ? LIMIT 1", post_id)
    if not post_rows:
        raise HTTPException(404, "Post not found")
    count_rows = await database.fetch(
        "SELECT COUNT(*) AS total FROM comments WHERE post_id = ?",
        post_id,
    )
    total = count_rows[0].get_int("total")
    rows = await database.fetch(
        """
        SELECT
            c.id AS comment_id,
            c.post_id AS post_id,
            c.body AS body,
            c.created_at AS comment_created_at,
            a.id AS author_id,
            a.username AS author_username,
            a.display_name AS author_display_name
        FROM comments c
        INNER JOIN authors a ON a.id = c.author_id
        WHERE c.post_id = ?
        ORDER BY c.created_at ASC, c.id ASC
        LIMIT ? OFFSET ?
        """,
        post_id,
        paging.per_page,
        paging.offset,
    )
    items = [
        CommentOut(
            id=row.get_int("comment_id"),
            post_id=row.get_int("post_id"),
            author=AuthorSummary(
                id=row.get_int("author_id"),
                username=row.get_str("author_username"),
                display_name=row.get_str("author_display_name"),
            ),
            body=row.get_str("body"),
            created_at=row.get_str("comment_created_at"),
        )
        for row in rows
    ]
    return CommentList(
        items=items,
        total=total,
        page=paging.page,
        per_page=paging.per_page,
        pages=_total_pages(total, paging.per_page),
    )


@app.delete("/posts/{post_id}/comments/{comment_id}", status_code=204)
async def delete_comment(
    post_id: int,
    comment_id: int,
    author: AuthorDep,
    database: DBDep,
) -> None:
    rows = await database.fetch(
        """
        SELECT c.author_id AS comment_author_id, p.author_id AS post_author_id
        FROM comments c
        INNER JOIN posts p ON p.id = c.post_id
        WHERE c.id = ? AND c.post_id = ?
        LIMIT 1
        """,
        comment_id,
        post_id,
    )
    if not rows:
        raise HTTPException(404, "Comment not found")
    row = rows[0]
    if row.get_int("comment_author_id") != author.id and row.get_int("post_author_id") != author.id:
        raise HTTPException(403, "Only the comment author or post author can delete this comment")
    await database.execute("DELETE FROM comments WHERE id = ?", comment_id)


app.run(
    host=os.getenv("BLOG_HOST", "127.0.0.1"),
    port=int(os.getenv("BLOG_PORT", "8000")),
    workers=int(os.getenv("BLOG_WORKERS", "1")),
)
