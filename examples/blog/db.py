import os
from xitosql import Database


def create_database() -> Database:
    url = os.getenv("DATABASE_URL", "")
    if url:
        return Database.from_url(url)
    host = os.getenv("MYSQL_HOST", "127.0.0.1")
    port = int(os.getenv("MYSQL_PORT", "3306"))
    user = os.getenv("MYSQL_USER", "root")
    password = os.getenv("MYSQL_PASSWORD", "")
    database = os.getenv("MYSQL_DATABASE", "blog")
    pool_size = int(os.getenv("MYSQL_POOL_SIZE", "10"))
    return Database(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        pool_size=pool_size,
    )


db = create_database()

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS authors (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(64) NOT NULL UNIQUE,
        display_name VARCHAR(120) NOT NULL,
        bio TEXT NULL,
        api_token VARCHAR(128) NOT NULL UNIQUE,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS posts (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        author_id BIGINT NOT NULL,
        slug VARCHAR(160) NOT NULL UNIQUE,
        title VARCHAR(200) NOT NULL,
        body TEXT NOT NULL,
        published BOOLEAN NOT NULL DEFAULT FALSE,
        published_at DATETIME NULL,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        CONSTRAINT fk_posts_author FOREIGN KEY (author_id) REFERENCES authors(id) ON DELETE CASCADE,
        INDEX idx_posts_author_id (author_id),
        INDEX idx_posts_published_created (published, created_at)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tags (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(64) NOT NULL UNIQUE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS post_tags (
        post_id BIGINT NOT NULL,
        tag_id BIGINT NOT NULL,
        PRIMARY KEY (post_id, tag_id),
        CONSTRAINT fk_post_tags_post FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
        CONSTRAINT fk_post_tags_tag FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE,
        INDEX idx_post_tags_tag_id (tag_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS comments (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        post_id BIGINT NOT NULL,
        author_id BIGINT NOT NULL,
        body TEXT NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT fk_comments_post FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
        CONSTRAINT fk_comments_author FOREIGN KEY (author_id) REFERENCES authors(id) ON DELETE CASCADE,
        INDEX idx_comments_post_created (post_id, created_at)
    )
    """,
]


async def ensure_schema() -> None:
    for statement in SCHEMA_STATEMENTS:
        await db.execute(statement)
