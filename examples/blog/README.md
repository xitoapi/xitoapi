# Blog API Example

A compiled blog posts API built with **XitoAPI**, **xitosql**, and **MySQL**.

## Features

- Create, paginated list, read, partial update (`PATCH`), full replace (`PUT`), and delete posts in MySQL
- Bearer token authentication on all write endpoints via `Depends`
- Parameterised queries (`?`) and explicit transaction `commit()` for multi-statement writes
- Automatic table creation on startup (`posts`)

## Prerequisites

- `xito`, `xitoapi`, and `xitosql` installed in your environment
- MySQL 8.0+ server
- `libmysqlclient` 8.0+ installed on the host:
  - macOS: `brew install mysql-client`
  - Ubuntu/Debian: `apt install libmysqlclient21` (or `libmysqlclient-dev`)

## Start MySQL

Using Docker:

```bash
docker run -d --name blog-mysql \
  -e MYSQL_ROOT_PASSWORD=changeme \
  -e MYSQL_DATABASE=blog \
  -p 127.0.0.1:3306:3306 \
  mysql:8.4
```

## Build

Compile `app.py` to a standalone native binary with `xito build`:

```bash
xito build examples/blog/app.py -o build/blog
```

## Run

Set the required environment variables and run the compiled binary:

```bash
export DATABASE_URL="mysql://root:changeme@127.0.0.1:3306/blog"
export BLOG_API_TOKEN="replace-with-a-random-token"
./build/blog
```

Optional environment variables:

- `HOST` (default: `127.0.0.1`)
- `PORT` (default: `8000`)

## Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/posts?page=1&page_size=20` | No | List posts with pagination (`page >= 1`, `1 <= page_size <= 100`) |
| `GET` | `/posts/{post_id}` | No | Fetch a single post (`404` if missing) |
| `POST` | `/posts` | Bearer token | Create a post (`201`) |
| `PATCH` | `/posts/{post_id}` | Bearer token | Partially update a post (`200`, `404` if missing) |
| `PUT` | `/posts/{post_id}` | Bearer token | Replace a post (`200`, `404` if missing) |
| `DELETE` | `/posts/{post_id}` | Bearer token | Delete a post (`204`, `404` if missing) |

Write requests must include `Authorization: Bearer <BLOG_API_TOKEN>` (missing or invalid tokens return `401`).

## Smoke Test

With the compiled binary running:

```bash
BASE_URL="http://127.0.0.1:8000" BLOG_API_TOKEN="replace-with-a-random-token" \
  bash examples/blog/smoke_test.sh
```

Stop and remove the Docker container when done:

```bash
docker rm -f blog-mysql
```
