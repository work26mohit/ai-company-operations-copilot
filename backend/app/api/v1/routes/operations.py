"""Read-only authenticated API routes for browsing authorized synthetic business records."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dependencies.auth import require_employee_or_admin
from app.models.user import User
from app.repositories.business_repository import BusinessAccessScope
from app.schemas.business import (
    CustomerListResponse,
    InvoiceListResponse,
    OrderListResponse,
    SupportTicketListResponse,
)
from app.services.business_service import BusinessOperationsService

router = APIRouter(prefix="/operations", tags=["operations"])


def _scope_for_user(user: User) -> BusinessAccessScope:
    return BusinessAccessScope(user_id=user.id, role=user.role)


@router.get(
    "/customers",
    response_model=CustomerListResponse,
    summary="List authorized customer accounts (read-only)",
)
async def list_customers(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CustomerListResponse:
    """Return paginated customer summaries scoped strictly by server authorization."""
    service = BusinessOperationsService(db=db, settings=settings)
    return await service.list_customers(
        scope=_scope_for_user(current_user), limit=limit, offset=offset
    )


@router.get(
    "/orders",
    response_model=OrderListResponse,
    summary="List authorized orders (read-only)",
)
async def list_orders(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderListResponse:
    """Return paginated order summaries scoped strictly by server authorization."""
    service = BusinessOperationsService(db=db, settings=settings)
    return await service.list_orders(
        scope=_scope_for_user(current_user), limit=limit, offset=offset
    )


@router.get(
    "/invoices",
    response_model=InvoiceListResponse,
    summary="List authorized invoices (read-only)",
)
async def list_invoices(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> InvoiceListResponse:
    """Return paginated invoices scoped strictly by server authorization."""
    service = BusinessOperationsService(db=db, settings=settings)
    return await service.list_invoices(
        scope=_scope_for_user(current_user), limit=limit, offset=offset
    )


@router.get(
    "/tickets",
    response_model=SupportTicketListResponse,
    summary="List authorized support tickets (read-only)",
)
async def list_tickets(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_employee_or_admin),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> SupportTicketListResponse:
    """Return paginated support tickets scoped strictly by server authorization."""
    service = BusinessOperationsService(db=db, settings=settings)
    return await service.list_tickets(
        scope=_scope_for_user(current_user), limit=limit, offset=offset
    )
