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
from tables import Author, Comment, Post

app = XitoAPI()

DBDep = Annotated[Database, Depends(get_db)]
AuthorDep = Annotated[CurrentAuthor, Depends(get_current_author)]

WRITE_ATTEMPTS = 5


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


def _check_length(field: str, value: str, limit: int) -> None:
    if len(value) > limit:
        raise HTTPException(422, f"{field} must be {limit} characters or fewer")


def _check_text(field: str, value: str) -> None:
    # A TEXT column is limited in bytes, not in characters.
    if len(value.encode()) > 65535:
        raise HTTPException(422, f"{field} must be 65535 bytes or fewer")


def _check_post(slug: str, title: str, body: str) -> None:
    if not slug or not title or not body:
        raise HTTPException(422, "slug, title, and body must not be empty")
    _check_length("slug", slug, 160)
    _check_length("title", title, 200)
    _check_text("body", body)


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


async def _get_tag_ids(database: Database, tags: List[str]) -> List[int]:
    """Creates missing tags outside the transaction of the post: requests that add
    the same tags in a different order would otherwise wait for each other."""
    if not tags:
        return []
    for name in tags:
        await database.execute("INSERT IGNORE INTO tags (name) VALUES (?)", name)
    rows = await database.fetch("SELECT id FROM tags WHERE name IN (?)", tags)
    return [row.get_int("id") for row in rows]


async def _set_post_tags(tx, post_id: int, tag_ids: List[int]) -> None:
    """Deletes single rows only: deleting all rows of a post that has none locks the
    gap in the index, where other requests insert the tags of their posts."""
    rows = await tx.fetch("SELECT tag_id FROM post_tags WHERE post_id = ?", post_id)
    current = [row.get_int("tag_id") for row in rows]
    for tag_id in current:
        if tag_id not in tag_ids:
            await tx.execute("DELETE FROM post_tags WHERE post_id = ? AND tag_id = ?", post_id, tag_id)
    for tag_id in tag_ids:
        if tag_id not in current:
            await tx.execute("INSERT INTO post_tags (post_id, tag_id) VALUES (?, ?)", post_id, tag_id)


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


def _raise_unless_deadlock(err: MySQLError, attempt: int) -> None:
    """MySQL undoes one of two transactions that wait for each other (1213), such as
    two edits that swap slugs. That one can simply run again."""
    if err.code == 1062:
        raise HTTPException(409, "A post with that slug already exists")
    if err.code != 1213 or attempt == WRITE_ATTEMPTS:
        raise HTTPException(500, "Database error")


async def _fetch_post_detail(database: Database, post_id: int) -> PostDetail:
    post = await Post.query().where("id", post_id).with_(Post.author).first()
    if post is None or post.author is None:
        raise HTTPException(404, "Post not found")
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
        id=post.id,
        slug=post.slug,
        title=post.title,
        body=post.body,
        published=post.published,
        published_at=post.published_at,
        created_at=post.created_at,
        updated_at=post.updated_at,
        author=AuthorSummary(
            id=post.author.id,
            username=post.author.username,
            display_name=post.author.display_name,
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
async def create_author(payload: AuthorCreate) -> AuthorCreated:
    username = payload.username.strip()
    display_name = payload.display_name.strip()
    if not username or not display_name:
        raise HTTPException(422, "username and display_name must not be empty")
    _check_length("username", username, 64)
    _check_length("display_name", display_name, 120)
    if payload.bio is not None:
        _check_text("bio", payload.bio.__val__())
    try:
        author = await Author.query().create(
            username=username,
            display_name=display_name,
            bio=payload.bio,
            api_token=generate_token(),
        )
    except MySQLError as err:
        if err.code == 1062:
            raise HTTPException(409, "Username already exists")
        raise HTTPException(500, "Database error")
    return AuthorCreated(
        id=author.id,
        username=author.username,
        display_name=author.display_name,
        bio=author.bio,
        api_token=author.api_token,
        created_at=author.created_at,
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


async def _insert_post(
    database: Database, author_id: int, slug: str, title: str, body: str, published: bool, tag_ids: List[int]
) -> int:
    async with database.transaction() as tx:
        if published:
            res = await tx.execute(
                """
                INSERT INTO posts (author_id, slug, title, body, published, published_at)
                VALUES (?, ?, ?, ?, 1, NOW())
                """,
                author_id,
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
                author_id,
                slug,
                title,
                body,
            )
        post_id = res.last_insert_id
        await _set_post_tags(tx, post_id, tag_ids)
        await tx.commit()
    return post_id


@app.post("/posts", status_code=201)
async def create_post(payload: PostCreate, author: AuthorDep, database: DBDep) -> PostDetail:
    slug = payload.slug.strip()
    title = payload.title.strip()
    body = payload.body.strip()
    _check_post(slug, title, body)
    tags = _clean_tags(payload.tags)
    post_id = 0
    for attempt in range(1, WRITE_ATTEMPTS + 1):
        try:
            tag_ids = await _get_tag_ids(database, tags)
            post_id = await _insert_post(database, author.id, slug, title, body, payload.published, tag_ids)
            break
        except MySQLError as err:
            _raise_unless_deadlock(err, attempt)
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


async def _edit_post(
    database: Database, author_id: int, post_id: int, payload: PostUpdate, tag_ids: List[int]
) -> None:
    async with database.transaction() as tx:
        existing_rows = await tx.fetch(
            "SELECT id, author_id, slug, title, body, published FROM posts WHERE id = ? LIMIT 1 FOR UPDATE",
            post_id,
        )
        if not existing_rows:
            raise HTTPException(404, "Post not found")
        existing = existing_rows[0]
        if existing.get_int("author_id") != author_id:
            raise HTTPException(403, "Only the post author can edit this post")

        new_slug = payload.slug.__val__().strip() if payload.slug is not None else existing.get_str("slug")
        new_title = payload.title.__val__().strip() if payload.title is not None else existing.get_str("title")
        new_body = payload.body.__val__().strip() if payload.body is not None else existing.get_str("body")
        _check_post(new_slug, new_title, new_body)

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
        if payload.tags is not None:
            await _set_post_tags(tx, post_id, tag_ids)
        await tx.commit()


@app.patch("/posts/{post_id}")
async def update_post(
    post_id: int,
    payload: PostUpdate,
    author: AuthorDep,
    database: DBDep,
) -> PostDetail:
    tags = _clean_tags(payload.tags.__val__()) if payload.tags is not None else []
    for attempt in range(1, WRITE_ATTEMPTS + 1):
        try:
            tag_ids = await _get_tag_ids(database, tags)
            await _edit_post(database, author.id, post_id, payload, tag_ids)
            break
        except MySQLError as err:
            _raise_unless_deadlock(err, attempt)
    return await _fetch_post_detail(database, post_id)


@app.delete("/posts/{post_id}", status_code=204)
async def delete_post(post_id: int, author: AuthorDep, database: DBDep) -> None:
    post = await Post.query().where("id", post_id).first()
    if post is None:
        raise HTTPException(404, "Post not found")
    if post.author_id != author.id:
        raise HTTPException(403, "Only the post author can delete this post")
    await database.execute("DELETE FROM posts WHERE id = ?", post_id)


@app.post("/posts/{post_id}/comments", status_code=201)
async def create_comment(
    post_id: int,
    payload: CommentCreate,
    author: AuthorDep,
) -> CommentOut:
    body = payload.body.strip()
    if not body:
        raise HTTPException(422, "Comment body must not be empty")
    _check_text("body", body)
    try:
        comment = await Comment.query().create(post_id=post_id, author_id=author.id, body=body)
    except MySQLError as err:
        if err.code == 1452:
            raise HTTPException(404, "Post not found")
        raise HTTPException(500, "Database error")
    return CommentOut(
        id=comment.id,
        post_id=comment.post_id,
        author=AuthorSummary(
            id=author.id,
            username=author.username,
            display_name=author.display_name,
        ),
        body=comment.body,
        created_at=comment.created_at,
    )


@app.get("/posts/{post_id}/comments")
async def list_comments(
    post_id: int,
    paging: PaginationDep,
    database: DBDep,
) -> CommentList:
    post = await Post.query().where("id", post_id).first()
    if post is None:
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
    comment = await Comment.query().where("id", comment_id).where("post_id", post_id).with_(Comment.post).first()
    if comment is None or comment.post is None:
        raise HTTPException(404, "Comment not found")
    if comment.author_id != author.id and comment.post.author_id != author.id:
        raise HTTPException(403, "Only the comment author or post author can delete this comment")
    await database.execute("DELETE FROM comments WHERE id = ?", comment_id)


app.run(
    host=os.getenv("BLOG_HOST", "127.0.0.1"),
    port=int(os.getenv("BLOG_PORT", "8000")),
    workers=int(os.getenv("BLOG_WORKERS", "1")),
)
