from typing import List, Optional
from xitoapi import BaseModel


class HealthOut(BaseModel):
    status: str
    database: str


class AuthorCreate(BaseModel):
    username: str
    display_name: str
    bio: Optional[str] = None


class AuthorSummary(BaseModel):
    id: int
    username: str
    display_name: str


class AuthorOut(BaseModel):
    id: int
    username: str
    display_name: str
    bio: Optional[str] = None
    post_count: int
    created_at: str


class AuthorCreated(BaseModel):
    id: int
    username: str
    display_name: str
    bio: Optional[str] = None
    api_token: str
    created_at: str


class PostCreate(BaseModel):
    slug: str
    title: str
    body: str
    published: bool = False
    tags: List[str] = []


class PostUpdate(BaseModel):
    slug: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    published: Optional[bool] = None
    tags: Optional[List[str]] = None


class CommentCreate(BaseModel):
    body: str


class CommentOut(BaseModel):
    id: int
    post_id: int
    author: AuthorSummary
    body: str
    created_at: str


class CommentList(BaseModel):
    items: List[CommentOut]
    total: int
    page: int
    per_page: int
    pages: int


class PostSummary(BaseModel):
    id: int
    slug: str
    title: str
    published: bool
    published_at: Optional[str] = None
    created_at: str
    updated_at: str
    author: AuthorSummary
    tags: List[str]
    comment_count: int


class PostDetail(BaseModel):
    id: int
    slug: str
    title: str
    body: str
    published: bool
    published_at: Optional[str] = None
    created_at: str
    updated_at: str
    author: AuthorSummary
    tags: List[str]
    comments: List[CommentOut]


class PostList(BaseModel):
    items: List[PostSummary]
    total: int
    page: int
    per_page: int
    pages: int
