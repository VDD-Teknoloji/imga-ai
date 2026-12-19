"""Tenant-scoped living documents, operational context and retention workspace."""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse
from imga_core.journey import JOURNEY_STAGES
from imga_db.models import (
    CustomerAccount,
    CustomerObservation,
    IntelligenceRevision,
    Review,
    Tenant,
    UserTenantRole,
)
from pydantic import Field, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, bind_tenant, require_role
from imga_api.db_deps import get_app_session
from imga_api.services.audit_service import AuditService
from imga_api.services.category_codes import valid_primary_codes
from imga_api.services.churn_scoring import score_customer
from imga_api.services.company_intelligence import diagnose_company, published_context
from imga_api.services.customer_profiles import (
    MAX_CUSTOMERS,
    ProfileCapacityError,
    StaleProfileError,
    create_candidates,
    import_profiles,
    list_candidates,
    review_signals,
)
from imga_api.services.date_bounds import day_ceil, day_floor
from imga_api.services.intelligence_schemas import (
    CompanyContext,
    Contract,
    CustomerProfile,
    CustomerUpdate,
    DocumentKind,
    DocumentUpdate,
    ExternalId,
    PrdDocument,
    ReviewSignals,
)
from imga_api.services.prd_service import export_markdown, interview, starter_document
from imga_api.services.x_reviews import erased_x_identity, lock_x_reviews

router = APIRouter(prefix="/tenants/me/intelligence", tags=["Company Intelligence"])
_Reader = Depends(
    require_role(UserTenantRole.TENANT_ADMIN, UserTenantRole.ANALYST, UserTenantRole.VIEWER)
)
_Writer = Depends(require_role(UserTenantRole.TENANT_ADMIN, UserTenantRole.ANALYST))
_Admin = Depends(require_role(UserTenantRole.TENANT_ADMIN))
Session = Annotated[AsyncSession, Depends(get_app_session)]


def _tenant(current: CurrentUser) -> UUID:
    if current.active_tenant_id is None:
        raise HTTPException(400, "Aktif kurum gerekli.")
    return current.active_tenant_id


async def _lock_tenant(
    session: AsyncSession, current: CurrentUser, *, lock_x: bool = False
) -> Tenant:
    await bind_tenant(session, current)
    if lock_x:
        # X writers acquire the advisory lock before touching tenant foreign keys.
        await lock_x_reviews(session, _tenant(current))
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == _tenant(current)).with_for_update())
    ).scalar_one_or_none()
    if tenant is None:
        raise HTTPException(404, "Kurum bulunamadı.")
    return tenant


async def _latest(
    session: AsyncSession, tenant_id: UUID, kind: DocumentKind
) -> IntelligenceRevision | None:
    return (
        await session.execute(
            select(IntelligenceRevision)
            .where(IntelligenceRevision.tenant_id == tenant_id, IntelligenceRevision.kind == kind)
            .order_by(IntelligenceRevision.revision.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _document(row: IntelligenceRevision | None, kind: DocumentKind) -> dict[str, Any]:
    content = (
        row.content
        if row
        else (
            CompanyContext().model_dump(mode="json")
            if kind == "company"
            else starter_document().model_dump(mode="json")
        )
    )
    result: dict[str, Any] = {
        "kind": kind,
        "revision": row.revision if row else 0,
        "status": row.status if row else "draft",
        "content": content,
        "created_at": row.created_at if row else None,
        "actor_id": row.actor_id if row else None,
    }
    if kind == "prd":
        result["interview"] = interview(PrdDocument.model_validate(content))
    return result


@router.get("/documents/{kind}")
async def get_document(
    kind: DocumentKind, current: Annotated[CurrentUser, _Reader], session: Session
) -> dict[str, Any]:
    async with session.begin():
        await bind_tenant(session, current)
        return _document(await _latest(session, _tenant(current), kind), kind)


@router.put("/documents/{kind}")
async def save_document(
    kind: DocumentKind,
    body: DocumentUpdate,
    current: Annotated[CurrentUser, _Writer],
    session: Session,
) -> dict[str, Any]:
    if (kind == "company") != isinstance(body.content, CompanyContext):
        raise HTTPException(422, "Belge türü ve içerik eşleşmiyor.")
    if body.status == "approved":
        if current.active_role != "tenant_admin" and not current.is_super_admin:
            raise HTTPException(403, "Yayınlama için kurum yöneticisi gerekli.")
        if (
            isinstance(body.content, PrdDocument)
            and not interview(body.content)["ready_for_approval"]
        ):
            raise HTTPException(422, "PRD onayı için kapsam içindeki bölümleri doğrulayın.")
        if isinstance(body.content, CompanyContext) and not body.content.name:
            raise HTTPException(422, "Yayınlama için şirket adı gerekli.")
    async with session.begin():
        tenant = await _lock_tenant(session, current)
        latest = await _latest(session, tenant.id, kind)
        version = latest.revision if latest else 0
        if version != body.expected_revision:
            raise HTTPException(409, "Belge değişti. Son sürümü açıp düzenlemenizi birleştirin.")
        if isinstance(body.content, CompanyContext) and body.status == "approved":
            known_codes = await valid_primary_codes(session, tenant.id)
            unknown_codes = {
                code for process in body.content.processes for code in process.category_codes
            } - known_codes
            if unknown_codes:
                raise HTTPException(
                    422, "Bilinmeyen süreç kategorileri: " + ", ".join(sorted(unknown_codes))
                )
        row = IntelligenceRevision(
            tenant_id=tenant.id,
            kind=kind,
            revision=version + 1,
            status=body.status,
            content=body.content.model_dump(mode="json"),
            actor_id=current.user_id,
        )
        session.add(row)
        if kind == "company" and body.status == "approved":
            tenant.settings = {
                **(tenant.settings or {}),
                "company_intelligence": row.content,
                "company_intelligence_revision": row.revision,
            }
        await session.flush()
        await AuditService(session).log(
            action="intelligence.document.saved",
            resource_type="intelligence_document",
            tenant_id=tenant.id,
            actor_user_id=current.user_id,
            details={"kind": kind, "revision": row.revision, "status": row.status},
        )
        return _document(row, kind)


@router.get("/documents/{kind}/history")
async def document_history(
    kind: DocumentKind,
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    before: int | None = Query(default=None, ge=1),
) -> list[dict[str, Any]]:
    async with session.begin():
        await bind_tenant(session, current)
        stmt = select(IntelligenceRevision).where(
            IntelligenceRevision.tenant_id == _tenant(current), IntelligenceRevision.kind == kind
        )
        if before is not None:
            stmt = stmt.where(IntelligenceRevision.revision < before)
        rows = (
            (await session.execute(stmt.order_by(IntelligenceRevision.revision.desc()).limit(20)))
            .scalars()
            .all()
        )
        return [_document(row, kind) for row in rows]


@router.get("/prd/export", response_class=PlainTextResponse)
async def download_prd(
    current: Annotated[CurrentUser, _Reader], session: Session
) -> PlainTextResponse:
    async with session.begin():
        await bind_tenant(session, current)
        row = await _latest(session, _tenant(current), "prd")
        document = PrdDocument.model_validate(row.content) if row else starter_document()
        return PlainTextResponse(
            export_markdown(document, row.revision if row else 0),
            media_type="text/markdown",
            headers={"Content-Disposition": 'attachment; filename="imga-prd.md"'},
        )


@router.get("/company/diagnostics")
async def company_diagnostics(
    current: Annotated[CurrentUser, _Reader], session: Session
) -> dict[str, Any]:
    async with session.begin():
        await bind_tenant(session, current)
        tenant = await session.get(Tenant, _tenant(current))
        settings = tenant.settings if tenant else {}
        context = CompanyContext.model_validate(published_context(settings))
        result = await diagnose_company(session, _tenant(current), context)
        result["published_revision"] = settings.get("company_intelligence_revision", 0)
        return result


async def _scored_customers(session: AsyncSession, current: CurrentUser) -> list[dict[str, Any]]:
    """Her müşteri hesabını güncel yorum sinyalleriyle puanlar; liste,
    kritik-100 ve harita uçları aynı yüklemeyi paylaşır (5000 satır bir
    kez okunur)."""
    rows = (
        (
            await session.execute(
                select(CustomerAccount)
                .where(CustomerAccount.tenant_id == _tenant(current))
                .limit(MAX_CUSTOMERS + 1)
            )
        )
        .scalars()
        .all()
    )
    if len(rows) > MAX_CUSTOMERS:
        raise HTTPException(
            422,
            "Bu çalışma alanı en çok 5000 müşteri destekler; bölümlenmiş değerlendirme gerekli.",
        )
    signals = await review_signals(session, _tenant(current))
    now = datetime.now(UTC).date()
    items: list[dict[str, Any]] = []
    for row in rows:
        profile = CustomerProfile.model_validate(row.profile)
        signal = signals.get(row.external_id, ReviewSignals())
        risk = score_customer(profile, signal, as_of=now)
        items.append(
            {
                "revision": row.revision,
                "profile": row.profile,
                "risk": risk.model_dump(mode="json"),
                "journey": {
                    "latest_stage": signal.latest_stage,
                    "stages": signal.stages,
                    "churn_intent": signal.churn_intent,
                },
            }
        )
    items.sort(
        key=lambda item: (
            -(item["risk"]["score"] if item["risk"]["score"] is not None else -1),
            -item["journey"]["churn_intent"],
            item["profile"]["external_id"],
        )
    )
    return items


@router.get("/customers")
async def list_customers(
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    search: str = Query(default="", max_length=128),
    band: Literal["all", "unknown", "low", "watch", "high", "critical", "inactive"] = "all",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    async with session.begin():
        await bind_tenant(session, current)
        scored = await _scored_customers(session, current)
        counts: dict[str, int] = {}
        items: list[dict[str, Any]] = []
        needle = search.casefold()
        for item in scored:
            counts[item["risk"]["band"]] = counts.get(item["risk"]["band"], 0) + 1
            if band != "all" and item["risk"]["band"] != band:
                continue
            profile = item["profile"]
            haystack = f"{profile['external_id']} {profile['name']} {profile['segment']}"
            if needle and needle not in haystack.casefold():
                continue
            items.append(item)
        total = len(items)
        return {
            "items": items[(page - 1) * page_size : page * page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
            "counts": counts,
            "account_count": len(scored),
            "capacity": MAX_CUSTOMERS,
            "method": "rules-v1",
            "is_probability": False,
        }


class CandidateSelection(Contract):
    external_ids: list[ExternalId] = Field(default_factory=list, max_length=MAX_CUSTOMERS)
    all: bool = False


def _candidate_window(
    date_from: datetime | None = None, date_to: datetime | None = None
) -> tuple[datetime, datetime]:
    end = date_to or datetime.now(UTC)
    if end.tzinfo is None:
        end = day_ceil(end.date()) if end.time() == datetime.min.time() else end.replace(tzinfo=UTC)
    start = date_from or end - timedelta(days=30)
    if start.tzinfo is None:
        start = (
            day_floor(start.date())
            if start.time() == datetime.min.time()
            else start.replace(tzinfo=UTC)
        )
    if start > end:
        raise HTTPException(422, "Başlangıç tarihi bitiş tarihinden sonra olamaz.")
    return start, end


CandidateWindow = Annotated[tuple[datetime, datetime], Depends(_candidate_window)]


@router.get("/customers/candidates")
async def customer_candidates(
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    window: CandidateWindow,
    suggested_only: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    async with session.begin():
        await bind_tenant(session, current)
        return await list_candidates(
            session, _tenant(current), *window, page, page_size, suggested_only
        )


@router.post("/customers/candidates")
async def add_customer_candidates(
    body: CandidateSelection,
    current: Annotated[CurrentUser, _Writer],
    session: Session,
    window: CandidateWindow,
    suggested_only: bool = False,
) -> dict[str, list[str]]:
    if bool(body.external_ids) == body.all:
        raise HTTPException(422, "Müşteri numaralarını veya tüm önerileri seçin.")
    async with session.begin():
        await _lock_tenant(session, current)
        try:
            return await create_candidates(
                session,
                _tenant(current),
                current.user_id,
                *window,
                None if body.all else body.external_ids,
                suggested_only,
            )
        except ProfileCapacityError as exc:
            raise HTTPException(422, "Kurum başına 5000 müşteri sınırı aşılır.") from exc


@router.get("/customers/critical")
async def critical_customers(
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """En kritik N müşteri: yalnız yeterli veriyle puanlanmış hesaplar,
    puan → ayrılma niyeti → kimlik sırasıyla. Yetersiz/eski/pasif
    hesaplar listeye GİRMEZ; sayıları ayrıca döner ki "veri yok" ile
    "risk yok" karışmasın."""
    async with session.begin():
        await bind_tenant(session, current)
        scored = await _scored_customers(session, current)
    ranked = [item for item in scored if item["risk"]["score"] is not None]
    excluded: dict[str, int] = {}
    for item in scored:
        if item["risk"]["score"] is None:
            status = item["risk"]["data_status"]
            excluded[status] = excluded.get(status, 0) + 1
    bands: dict[str, int] = {}
    for item in ranked[:limit]:
        bands[item["risk"]["band"]] = bands.get(item["risk"]["band"], 0) + 1
    return {
        "items": ranked[:limit],
        "limit": limit,
        "ranked_total": len(ranked),
        "excluded": excluded,
        "bands": bands,
        "account_count": len(scored),
        "as_of": datetime.now(UTC).date().isoformat(),
        "method": "rules-v1",
        "is_probability": False,
    }


@router.get("/customers/map")
async def customer_map(
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    limit: int = Query(default=1000, ge=1, le=MAX_CUSTOMERS),
) -> dict[str, Any]:
    """Harita/ağaç görünümleri için düz düğüm listesi: segment → müşteri
    (ağaç haritası) ve yolculuk aşaması → risk bandı → müşteri (ağaç)
    istemci tarafında bu tek yükten kurulur. Puan sırasına göre ilk
    ``limit`` hesap; büyüklük için gelir yoksa puan kullanılır."""
    async with session.begin():
        await bind_tenant(session, current)
        scored = await _scored_customers(session, current)
    nodes: list[dict[str, Any]] = []
    for item in scored[:limit]:
        profile = item["profile"]
        risk = item["risk"]
        review_signals = risk.get("review_signals") or {}
        nodes.append(
            {
                "external_id": profile["external_id"],
                "name": profile["name"],
                "segment": profile.get("segment") or "",
                "lifecycle": profile.get("lifecycle"),
                "owner": profile.get("owner") or "",
                "outcome": profile.get("outcome"),
                "band": risk["band"],
                "score": risk["score"],
                "data_status": risk["data_status"],
                "stage": item["journey"]["latest_stage"],
                "churn_intent": item["journey"]["churn_intent"],
                "annual_revenue": profile.get("annual_revenue"),
                "currency": profile.get("currency"),
                "reviews_30d": int(review_signals.get("total") or 0),
                "negative_30d": int(review_signals.get("negative") or 0),
            }
        )
    stage_counts: dict[str, int] = dict.fromkeys(JOURNEY_STAGES, 0)
    stage_counts["atanmamis"] = 0
    for node in nodes:
        stage_counts[node["stage"] or "atanmamis"] += 1
    return {
        "nodes": nodes,
        "stages": list(JOURNEY_STAGES),
        "stage_counts": stage_counts,
        "account_count": len(scored),
        "truncated": len(scored) > limit,
        "as_of": datetime.now(UTC).date().isoformat(),
        "method": "rules-v1",
        "is_probability": False,
    }


async def _save_customer(
    session: AsyncSession,
    current: CurrentUser,
    profile: CustomerProfile,
    expected: int | None,
    signals: dict[str, ReviewSignals],
) -> dict[str, Any]:
    key = (_tenant(current), profile.external_id)
    row = await session.get(CustomerAccount, key)
    version = row.revision if row else 0
    if expected is not None and expected != version:
        raise HTTPException(409, f"Müşteri kaydı değişti: {profile.external_id}")
    if row and profile.observed_on < CustomerProfile.model_validate(row.profile).observed_on:
        raise HTTPException(
            409, f"Eski gözlem güncel verinin üstüne yazılamaz: {profile.external_id}"
        )
    risk = score_customer(
        profile, signals.get(profile.external_id, ReviewSignals()), as_of=datetime.now(UTC).date()
    )
    payload = profile.model_dump(mode="json")
    if row is None:
        row = CustomerAccount(tenant_id=key[0], external_id=key[1], revision=1, profile=payload)
        session.add(row)
    else:
        row.profile = payload
        row.revision = version + 1
    await session.flush()
    session.add(
        CustomerObservation(
            tenant_id=key[0],
            external_id=key[1],
            revision=row.revision,
            profile=payload,
            risk=risk.model_dump(mode="json"),
            actor_id=current.user_id,
        )
    )
    return {"revision": row.revision, "profile": payload, "risk": risk.model_dump(mode="json")}


@router.put("/customers/{external_id}")
async def save_customer(
    external_id: str,
    body: CustomerUpdate,
    current: Annotated[CurrentUser, _Writer],
    session: Session,
) -> dict[str, Any]:
    if external_id != body.profile.external_id:
        raise HTTPException(422, "Müşteri kimlikleri eşleşmiyor.")
    async with session.begin():
        await _lock_tenant(session, current)
        count = (
            await session.execute(
                select(func.count())
                .select_from(CustomerAccount)
                .where(CustomerAccount.tenant_id == _tenant(current))
            )
        ).scalar_one()
        if body.expected_revision == 0 and count >= MAX_CUSTOMERS:
            raise HTTPException(422, "5000 müşteri sınırına ulaşıldı.")
        return await _save_customer(
            session,
            current,
            body.profile,
            body.expected_revision,
            await review_signals(session, _tenant(current)),
        )


@router.get("/customers/{external_id}/history")
async def customer_history(
    external_id: str,
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    before: int | None = Query(default=None, ge=1),
) -> list[dict[str, Any]]:
    async with session.begin():
        await bind_tenant(session, current)
        stmt = select(CustomerObservation).where(
            CustomerObservation.tenant_id == _tenant(current),
            CustomerObservation.external_id == external_id,
        )
        if before is not None:
            stmt = stmt.where(CustomerObservation.revision < before)
        rows = (
            (await session.execute(stmt.order_by(CustomerObservation.revision.desc()).limit(20)))
            .scalars()
            .all()
        )
        return [
            {
                "revision": row.revision,
                "profile": row.profile,
                "risk": row.risk,
                "created_at": row.created_at,
            }
            for row in rows
        ]


@router.delete("/customers/{external_id}", status_code=204)
async def delete_customer(
    external_id: str, current: Annotated[CurrentUser, _Admin], session: Session
) -> None:
    async with session.begin():
        is_x = re.fullmatch(r"x-@[A-Za-z0-9_]{1,64}", external_id) is not None
        await _lock_tenant(session, current, lock_x=is_x)
        # Erase history via composite cascade and detach legacy review identities.
        await session.execute(
            update(Review)
            .where(Review.tenant_id == _tenant(current), Review.customer_external_id == external_id)
            .values(customer_external_id=None, **(erased_x_identity() if is_x else {}))
        )
        await session.execute(
            delete(CustomerAccount).where(
                CustomerAccount.tenant_id == _tenant(current),
                CustomerAccount.external_id == external_id,
            )
        )
        await AuditService(session).log(
            action="intelligence.customer.erased",
            resource_type="customer_account",
            tenant_id=_tenant(current),
            actor_user_id=current.user_id,
        )


@router.get("/customer-import/template", response_class=PlainTextResponse)
async def customer_template(current: Annotated[CurrentUser, _Writer]) -> PlainTextResponse:
    _tenant(current)
    return PlainTextResponse(
        "external_id,name,source,observed_on,lifecycle,last_activity_on,expected_activity_days,orders_current_30d,orders_previous_30d,usage_current_30d,usage_previous_30d,overdue_invoices,cancellation_requested,renewal_on,owner,next_action,follow_up_on,outcome\n",
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="imga-customers.csv"'},
    )


def parse_customer_csv(raw: bytes) -> list[CustomerProfile]:
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        fields = reader.fieldnames or []
        if (
            not fields
            or len(set(fields)) != len(fields)
            or not {"external_id", "name", "source", "observed_on"}.issubset(fields)
        ):
            raise ValueError(
                "Benzersiz başlıklar ve external_id,name,source,observed_on kolonları gerekli."
            )
        if set(fields) - CustomerProfile.model_fields.keys():
            raise ValueError("CSV tanınmayan kolon içeriyor.")
        profiles: list[CustomerProfile] = []
        seen: set[str] = set()
        for line, record in enumerate(reader, 2):
            if len(profiles) >= MAX_CUSTOMERS:
                raise ValueError("CSV en çok 5000 müşteri içerebilir.")
            if None in record:
                raise ValueError(f"Satır {line}: kolon sayısı başlıkla eşleşmiyor.")
            values = {
                key: value for key, value in record.items() if value is not None and value.strip()
            }
            try:
                profile = CustomerProfile.model_validate(values)
            except ValidationError as exc:
                # Pydantic's input values may contain PII; return locations, not the raw row.
                locations = ", ".join(
                    ".".join(str(part) for part in error["loc"]) for error in exc.errors()
                )
                raise ValueError(
                    f"Satır {line}: geçersiz alanlar ({locations}). Tarihler YYYY-MM-DD olmalı."
                ) from exc
            if profile.external_id in seen:
                raise ValueError(f"Satır {line}: tekrarlanan müşteri kimliği.")
            seen.add(profile.external_id)
            profiles.append(profile)
        if not profiles:
            raise ValueError("CSV müşteri kaydı içermiyor.")
        return profiles
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("UTF-8 kodlanmış, virgülle ayrılmış CSV gerekli.") from exc


@router.post("/customer-import")
async def import_customers(
    file: UploadFile, current: Annotated[CurrentUser, _Writer], session: Session
) -> dict[str, int]:
    raw = await file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(413, "CSV en çok 5 MiB olabilir.")
    try:
        profiles = parse_customer_csv(raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    async with session.begin():
        await _lock_tenant(session, current)
        try:
            imported = await import_profiles(session, _tenant(current), current.user_id, profiles)
        except ProfileCapacityError as exc:
            raise HTTPException(422, "Kurum başına 5000 müşteri sınırı aşılır.") from exc
        except StaleProfileError as exc:
            raise HTTPException(409, f"Eski gözlem güncel verinin üstüne yazılamaz: {exc}") from exc
        return {"imported": imported}
