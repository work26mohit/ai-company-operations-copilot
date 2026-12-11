"""User-isolated hybrid retrieval route (FAISS + BM25 + RRF)."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin
from app.models.user import User
from app.retrieval.hybrid_retriever import HybridRetrieverService
from app.schemas.document import RetrievalSearchRequest, RetrievalSearchResponse

router = APIRouter(prefix="/retrieval", tags=["retrieval"])


@router.post(
    "/search",
    response_model=RetrievalSearchResponse,
    summary="Search authenticated user's knowledge documents using FAISS, BM25, or hybrid RRF",
)
async def search_knowledge(
    payload: RetrievalSearchRequest,
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RetrievalSearchResponse:
    """Execute user-isolated semantic, keyword, or RRF hybrid retrieval."""
    retriever = HybridRetrieverService(db=db, settings=settings)
    return await retriever.search(owner_user_id=current_user.id, request=payload)
