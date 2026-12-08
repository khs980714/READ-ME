"""임베딩 생성 · 난이도/카테고리 자동 분류 API (Django가 호출).

분류 로직과 프롬프트는 chains/classify.py, prompts/classify/*.md에 있습니다.
"""

from fastapi import APIRouter
from pydantic import BaseModel

from chains import classify
from db import upsert_embedding
from llm import get_embeddings

router = APIRouter()


class EmbedBookRequest(BaseModel):
    book_list_id: int
    title: str
    description: str


class EmbedBookResponse(BaseModel):
    book_list_id: int
    status: str


class ClassifyRequest(BaseModel):
    title: str
    description: str
    reviews: list[str] = []


class ClassifyResponse(BaseModel):
    difficulty: str


class ClassifyCategoryRequest(BaseModel):
    title: str
    description: str


class ClassifyCategoryResponse(BaseModel):
    categories: list[str]


@router.post("/book", response_model=EmbedBookResponse)
async def embed_book(req: EmbedBookRequest):
    """도서 제목+설명을 임베딩하여 pgvector에 저장 (book_list 단위).

    llm.get_embeddings 내부에서 8,000자 한도가 적용됩니다.
    """
    text = f"{req.title}\n{req.description}".strip()
    embedding = await get_embeddings(text)
    await upsert_embedding(req.book_list_id, embedding)
    return EmbedBookResponse(book_list_id=req.book_list_id, status="ok")


@router.post("/classify", response_model=ClassifyResponse)
async def classify_difficulty(req: ClassifyRequest):
    """리뷰 + 도서 정보를 LLM으로 분석하여 난이도 반환."""
    difficulty = await classify.classify_difficulty(req.title, req.description, req.reviews)
    return ClassifyResponse(difficulty=difficulty)


@router.post("/classify-category", response_model=ClassifyCategoryResponse)
async def classify_category(req: ClassifyCategoryRequest):
    """도서 정보를 LLM으로 분석하여 카테고리 목록 반환 (1~3개)."""
    categories = await classify.classify_category(req.title, req.description)
    return ClassifyCategoryResponse(categories=categories)
