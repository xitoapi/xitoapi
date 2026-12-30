from typing import Optional

from xitosql import BelongsTo, Field, Model

from db import db

Model.use(db)


class Author(Model):
    id: int = Field(primary_key=True)
    username: str
    display_name: str
    bio: Optional[str]
    api_token: str
    created_at: str


class Post(Model):
    id: int = Field(primary_key=True)
    author_id: int
    slug: str
    title: str
    body: str
    published: bool
    published_at: Optional[str]
    created_at: str
    updated_at: str

    author: Optional[Author] = BelongsTo(model=Author, local_key="author_id", foreign_key="id")


class Comment(Model):
    id: int = Field(primary_key=True)
    post_id: int
    author_id: int
    body: str
    created_at: str

    post: Optional[Post] = BelongsTo(model=Post, local_key="post_id", foreign_key="id")
