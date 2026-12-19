"""Shared transaction and error handling for both category expert entry points."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, bind_tenant
from imga_api.services.category_expert import ExpertError

_ERRORS = {
    "not_found": (404, "Yorum bulunamadı.", "Review not found."),
    "deleted": (
        422,
        "Silinmiş yorumun kategorisi değerlendirilemez.",
        "A deleted review cannot be evaluated.",
    ),
    "excluded": (
        422,
        "Veri kalitesi nedeniyle kapsam dışı bırakılan yorum değerlendirilemez.",
        "This review is excluded by the data quality rules and cannot be evaluated.",
    ),
    "uncategorized": (
        422,
        "Bu yoruma henüz bir kategori atanmamış.",
        "This review has no assigned category.",
    ),
    "stale": (
        409,
        "Değerlendirme sırasında sınıflandırma değişti. Lütfen tekrar deneyin.",
        "The classification changed during evaluation. Please try again.",
    ),
    "not_configured": (
        503,
        "Kurum için bir yapay zekâ anahtarı tanımlanmamış.",
        "No AI provider key is configured for this organization.",
    ),
    "credit_exhausted": (
        402,
        "Yapay zekâ sağlayıcısının kredisi tükendi.",
        "The AI provider is out of credit.",
    ),
    "rate_limited": (
        429,
        "İstek sınırına ulaşıldı. Lütfen daha sonra tekrar deneyin.",
        "The request limit was reached. Please try again later.",
    ),
    "timeout": (
        504,
        "Kategori değerlendirmesi zaman aşımına uğradı.",
        "The category evaluation timed out.",
    ),
    "provider_error": (
        502,
        "Yapay zekâ sağlayıcısından geçerli bir yanıt alınamadı.",
        "The AI provider did not return a valid answer.",
    ),
}


@asynccontextmanager
async def expert_transaction(session: AsyncSession, current: CurrentUser) -> AsyncIterator[None]:
    failure: ExpertError | None = None
    async with session.begin():
        await bind_tenant(session, current)
        try:
            yield
        except ExpertError as exc:
            # Commit failed call audits before propagating the HTTP error.
            failure = exc
    if failure:
        status, tr, en = _ERRORS[failure.code]
        raise HTTPException(
            status, detail={"code": failure.code, "message_tr": tr, "message_en": en}
        ) from failure
