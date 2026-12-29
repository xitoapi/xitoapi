# Blog API Example (XitoAPI + xitosql)

A multi-file blog API built with [XitoAPI](https://github.com/xitoapi/xitoapi) and [xitosql](https://github.com/xitoapi/xitosql) on MySQL 8.4, compiled to a native binary with `xito build`.

It goes beyond basic single-table CRUD to exercise how XitoAPI and `xitosql` behave in a realistic service:
- Related tables (`authors`, `posts`, `tags`, `post_tags`, `comments`) with foreign keys and `JOIN` queries
- Bearer token authentication via `Depends` (with chained `get_db` -> `get_current_author` dependencies and per-resource ownership checks)
- Transactional multi-statement writes (`POST /posts` and `PATCH /posts/{post_id}` sync tags inside `async with db.transaction() as tx:`)
- Pagination and multi-filter search (`page`, `per_page`, `author_id`, `published`, `tag`, `q`) plus batch tag loading via `IN (?)`
- Explicit HTTP error handling (`401`, `403`, `404`, `409` on MySQL error `1062`, `422` validation)

## Files

- `app.py` — XitoAPI routes, startup schema hook, pagination dependency, and transactional handlers
- `models.py` — `BaseModel` request/response schemas (including nested models and optional fields)
- `auth.py` — `Depends`-based Bearer token lookup against MySQL and `get_db` dependency
- `db.py` — `xitosql.Database` configuration from environment variables and startup DDL
- `schema.sql` — standalone MySQL DDL reference
- `smoke_test.sh` — end-to-end smoke test script covering all endpoints, auth, filters, comments, and error codes

## Prerequisites

- MySQL 8.4 (or 8.0+) and `libmysqlclient` installed (`brew install mysql-client` on macOS, `apt install libmysqlclient21` on Ubuntu)
- `xitoapi` and `xitosql` installed in your environment

Start a local MySQL 8.4 container for development:

```bash
docker run -d --name xito-blog-mysql \
  -e MYSQL_ROOT_PASSWORD=blogdev \
  -e MYSQL_DATABASE=blog \
  -p 127.0.0.1:3309:3306 \
  mysql:8.4
```

## Build and Run

`xitosql` is compiled-only, so build with `xito build` rather than running under CPython:

```bash
xito check examples/blog/app.py
xito build examples/blog/app.py -o build/blog
```

Run the compiled binary with database configuration via environment variables (`DATABASE_URL` or `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE`, `MYSQL_POOL_SIZE`):

```bash
DATABASE_URL="mysql://root:blogdev@127.0.0.1:3309/blog" \
BLOG_HOST=127.0.0.1 \
BLOG_PORT=8000 \
BLOG_WORKERS=1 \
build/blog
```

Tables are created automatically on startup (`@app.on_event("startup")`). You can also load `examples/blog/schema.sql` manually if preferred.

Run the smoke test script against the running server:

```bash
BASE_URL=http://127.0.0.1:8000 bash examples/blog/smoke_test.sh
```

## Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | No | Checks MySQL connectivity (`SELECT 1`) |
| `POST` | `/authors` | No | Create an author; returns a one-time `api_token` (`201`, `409` on duplicate) |
| `GET` | `/authors` | No | List authors with `post_count` (`LEFT JOIN` + `GROUP BY`) |
| `GET` | `/authors/{author_id}` | No | Fetch a single author with `post_count` (`404` if missing) |
| `POST` | `/posts` | Bearer | Create a post and sync tags in a transaction (`201`, `409` on duplicate slug) |
| `GET` | `/posts` | No | Paginated post list with `author_id`, `published`, `tag`, `q` filters and comment counts |
| `GET` | `/posts/{post_id}` | No | Read a post with author, tags, and comments (`404` if missing) |
| `PATCH` | `/posts/{post_id}` | Bearer | Partial update + optional tag replacement in a transaction (`403` if not owner) |
| `DELETE` | `/posts/{post_id}` | Bearer | Delete a post and cascade tags/comments (`204`, `403` if not owner) |
| `POST` | `/posts/{post_id}/comments` | Bearer | Add a comment to a post (`201`, `404` if post missing) |
| `GET` | `/posts/{post_id}/comments` | No | Paginated comments for a post (`404` if post missing) |
| `DELETE` | `/posts/{post_id}/comments/{comment_id}` | Bearer | Delete a comment (`204`, allowed for comment author or post author) |

## Quick Walkthrough

```bash
# 1. Health check
curl -s http://127.0.0.1:8000/health

# 2. Create an author and capture the bearer token
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/authors \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","display_name":"Alice Doe","bio":"Compiler notes"}' \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['api_token'])")

# 3. Create a post with tags (requires Bearer auth)
curl -s -X POST http://127.0.0.1:8000/posts \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"slug":"hello-xito","title":"Hello XitoAPI","body":"Native Python web APIs.","published":true,"tags":["python","mysql"]}'

# 4. List posts with pagination and filtering
curl -s "http://127.0.0.1:8000/posts?page=1&per_page=10&published=true&tag=mysql&q=native"

# 5. Add a comment
curl -s -X POST http://127.0.0.1:8000/posts/1/comments \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"body":"First comment!"}'

# 6. Update and delete
curl -s -X PATCH http://127.0.0.1:8000/posts/1 \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"Updated Title","tags":["python","codon"]}'

curl -i -X DELETE http://127.0.0.1:8000/posts/1 \
  -H "Authorization: Bearer $TOKEN"
```

---

## Experience Review: XitoAPI + xitosql in Real Use

### What Worked Well
- **Multi-file structure and `BaseModel` composition**: Splitting the app across `app.py`, `models.py`, `auth.py`, and `db.py` worked cleanly with `xito check` and `xito build`. Nested `BaseModel` responses (`PostDetail` -> `AuthorSummary` + `List[CommentOut]`), `Optional` fields, and `Optional[List[str]]` partial updates serialized and validated as expected.
- **Dependency injection (`Depends`)**: Chained async dependencies (`get_db` -> `get_current_author`), class-based dependencies (`Pagination = Depends()`), `Optional` async dependencies, and `HTTPException` with custom headers (`WWW-Authenticate: Bearer`) all worked smoothly.
- **Core `xitosql` features**: `Database.from_url`, parameterized queries, `IN (?)` list expansion, `MySQLError.code` inspection (`1062` duplicate key, `1452` FK violation), and `async with db.transaction() as tx:` (including automatic rollback on uncaught exceptions and uncommitted exits) behaved reliably under both single-worker and multi-worker (`BLOG_WORKERS=4`) concurrent load.
- **Build-time guardrails**: Most unsupported FastAPI features (`@app.on_event("shutdown")`, `yield` dependencies, `Query(ge=...)`, `app.exception_handler`, `get(dependencies=...)`, `XitoAPI(title=...)`, `from xitoapi import Header`) fail fast during `xito check` with clear, single-line error messages.

### What Didn't Work / Friction Points
- **`xitosql` crashes at runtime on non-`None` `Optional[T]` parameters** ([xitoapi/xitosql#6](https://github.com/xitoapi/xitosql/issues/6)): Passing `Optional[str]` or `Optional[int]` directly to `db.execute()` / `db.fetch()` compiles cleanly and works for `None`, but raises `TypeError: 'cannot use this type in a query'` at runtime when non-`None`. We had to work around this by branching SQL (`VALUES (?, NULL)` vs `VALUES (?, ?)`) and unwrapping with `.__val__()`.
- **`xitosql` silently shadows duplicate column names in `JOIN`s** ([xitoapi/xitosql#7](https://github.com/xitoapi/xitosql/issues/7)): `SELECT 1 AS id, 2 AS id` silently returns `2` for `row.get_int("id")`, and there is no positional column access. Every `JOIN` query in this app had to explicitly alias overlapping columns (`p.id AS post_id`, `a.id AS author_id`, etc.).
- **No dynamic parameter binding for filtered `WHERE` clauses** ([xitoapi/xitosql#8](https://github.com/xitoapi/xitosql/issues/8)): Because `*args` requires a compile-time tuple and Codon lists are homogeneous, building dynamic filter queries (`GET /posts?author_id=...&published=...&tag=...&q=...`) cannot unpack a parameter list. We worked around this with fixed-arity sentinel predicates (`(? = 0 OR col = ?)`).
- **`Response` parameter injection gives a misleading compile error** ([xitoapi/xitoapi#16](https://github.com/xitoapi/xitoapi/issues/16)): Unlike `request: Request`, declaring `response: Response` in a handler falls through to query-parameter parsing and emits a multi-line Codon realization error instead of injecting a response or reporting a clear build error.
- **Bodyless `204` responses still emit `content-type: application/json`** ([xitoapi/xitoapi#17](https://github.com/xitoapi/xitoapi/issues/17)): `DELETE` endpoints with `status_code=204` omit the body but still send `content-type: application/json`.
- **No shutdown lifecycle hook for closing DB pools** ([xitoapi/xitoapi#18](https://github.com/xitoapi/xitoapi/issues/18)): `@app.on_event("shutdown")` and `lifespan` are unsupported, leaving nowhere to call `db.close()` on worker exit.
- **Compiled-only iteration loop with `xitosql`**: Because `xitosql` raises `ImportError` in CPython, XitoAPI's fast CPython dev-reload mode (`python app.py`) cannot be used on DB-backed apps; every edit requires `xito check` / `xito build` (~11–14s per build).
- **Missing FastAPI / Pydantic / stdlib conveniences**: No `Header(...)`, `APIRouter`, route-level `dependencies=[Depends(...)]`, `Query(ge=..., le=...)` (tracked in [xitoapi/xitoapi#8](https://github.com/xitoapi/xitoapi/issues/8) and [xitoapi/xitoapi#14](https://github.com/xitoapi/xitoapi/issues/14)), and Codon's stdlib lacks `hashlib` and `secrets` (so this example generates tokens via `/dev/urandom` instead of `secrets.token_hex` + SHA-256 hashing).
