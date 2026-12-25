"""FastAPI REST API routes for AI Nature Content Production Studio."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_settings, get_studio_config
from app.db.base import utcnow
from app.db.models import (
    AmbientAudioAsset,
    ApprovalDecision,
    AuditEvent,
    ExportBundle,
    MotionPlanRecord,
    ProductionJob,
    QualityInspection,
    SourceAsset,
    StageRun,
    VideoGeneration,
)
from app.db.session import check_db_health, get_db
from app.orchestrator.engine import MasterOrchestrator
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.api import (
    CreateJobRequest,
    DashboardStatsOut,
    GateDecisionRequest,
    JobSummaryOut,
    ResearchRunRequest,
    RetryJobRequest,
    SourceApprovalRequest,
    SourceAssetOut,
)
from app.schemas.domain import ApprovalDecisionType, JobStatus, WorkflowStage
from app.services.ambient_audio import scan_ambient_audio_folder
from app.services.flow_handoff import queue_flow_clip
from app.services.schedule_service import compute_schedule_status
from app.storage import get_storage
from app.storage.local import LocalObjectStorage

router = APIRouter(prefix="/api/v1")


def _orch() -> MasterOrchestrator:
    return MasterOrchestrator(get_settings(), get_studio_config(), get_storage())


def _asset_out(a: SourceAsset) -> SourceAssetOut:
    storage = get_storage()
    return SourceAssetOut(
        id=a.id,
        origin=a.origin,
        source_url=a.source_url,
        photographer=a.photographer,
        license_name=a.license_name,
        usage_permitted=a.usage_permitted,
        attribution_required=a.attribution_required,
        attribution_text=a.attribution_text,
        is_ai_generated=a.is_ai_generated,
        is_synthetic_test_fixture=a.is_synthetic_test_fixture,
        authenticity_verified=a.authenticity_verified,
        authenticity_notes=a.authenticity_notes,
        category=a.category,
        title=a.title,
        width=a.width,
        height=a.height,
        crop_retention_ratio=a.crop_retention_ratio,
        approval_status=a.approval_status,
        approval_notes=a.approval_notes,
        storage_key=a.storage_key,
        preview_url=storage.get_url(a.storage_key) if a.storage_key else None,
        cropped_preview_url=storage.get_url(a.cropped_storage_key) if a.cropped_storage_key else None,
        created_at=a.created_at,
    )


def _job_summary(db: Session, job: ProductionJob) -> JobSummaryOut:
    storage = get_storage()
    qa = (
        db.query(QualityInspection)
        .filter_by(job_id=job.id)
        .order_by(QualityInspection.created_at.desc())
        .first()
    )
    return JobSummaryOut(
        id=job.id,
        title=job.title,
        category=job.category,
        source_asset_id=job.source_asset_id,
        current_stage=job.current_stage,
        status=job.status,
        video_provider=job.video_provider,
        target_duration_sec=job.target_duration_sec,
        dry_run=job.dry_run,
        scheduled_post_for=job.scheduled_post_for,
        last_error=job.last_error,
        final_video_url=storage.get_url(job.final_video_storage_key) if job.final_video_storage_key else None,
        thumbnail_url=storage.get_url(job.thumbnail_storage_key) if job.thumbnail_storage_key else None,
        export_bundle_id=job.export_bundle_id,
        latest_qa_passed=qa.passed if qa else None,
        latest_qa_score=qa.overall_score if qa else None,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@router.get("/health")
def health() -> dict[str, Any]:
    db_info = check_db_health()
    settings = get_settings()
    return {
        "status": "ok",
        "database": db_info,
        "storage_backend": settings.storage_backend,
        "providers": settings.provider_status(),
    }


@router.get("/config")
def studio_config() -> dict[str, Any]:
    cfg = get_studio_config()
    settings = get_settings()
    return {
        "brand": cfg.brand.model_dump(),
        "categories": [c.model_dump() for c in cfg.categories],
        "video_spec": cfg.video_spec.model_dump(),
        "qa_thresholds": cfg.qa_thresholds.model_dump(),
        "schedule": compute_schedule_status(),
        "providers": settings.provider_status(),
        "folders": {
            "photos_inbox": str(settings.resolve_path(settings.photos_inbox_dir)),
            "ambient_audio": str(settings.resolve_path(settings.ambient_audio_dir)),
            "manual_clips": str(settings.resolve_path(settings.manual_clips_dir)),
            "exports": str(settings.resolve_path(settings.exports_dir)),
        },
    }


@router.get("/dashboard/stats", response_model=DashboardStatsOut)
def dashboard_stats(db: Session = Depends(get_db)) -> DashboardStatsOut:
    settings = get_settings()
    return DashboardStatsOut(
        total_sources=db.query(SourceAsset).count(),
        pending_source_approvals=db.query(SourceAsset).filter_by(approval_status="pending").count(),
        approved_sources=db.query(SourceAsset).filter_by(approval_status="approved").count(),
        total_jobs=db.query(ProductionJob).count(),
        awaiting_source_approval_jobs=db.query(ProductionJob)
        .filter_by(current_stage=WorkflowStage.SOURCE_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value)
        .count(),
        awaiting_human_approval_jobs=db.query(ProductionJob)
        .filter_by(current_stage=WorkflowStage.HUMAN_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value)
        .count(),
        awaiting_dropin_jobs=db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_DROPIN.value).count(),
        completed_exports=db.query(ExportBundle).count(),
        failed_jobs=db.query(ProductionJob).filter_by(status=JobStatus.FAILED.value).count(),
        ambient_audio_count=db.query(AmbientAudioAsset).count(),
        schedule_status=compute_schedule_status(),
        providers=settings.provider_status(),
    )


@router.get("/approvals/pending")
def pending_approvals(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Summary endpoint polled by the Windows startup/pre-post approval reminder."""
    source_jobs = (
        db.query(ProductionJob)
        .filter_by(current_stage=WorkflowStage.SOURCE_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value)
        .all()
    )
    final_jobs = (
        db.query(ProductionJob)
        .filter_by(current_stage=WorkflowStage.HUMAN_APPROVAL.value, status=JobStatus.AWAITING_APPROVAL.value)
        .all()
    )
    dropin_jobs = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_DROPIN.value).all()
    pending_sources = db.query(SourceAsset).filter_by(approval_status="pending").count()
    return {
        "schedule": compute_schedule_status(),
        "pending_source_assets": pending_sources,
        "source_approval_jobs": [{"id": j.id, "title": j.title, "category": j.category} for j in source_jobs],
        "human_approval_jobs": [{"id": j.id, "title": j.title, "category": j.category} for j in final_jobs],
        "awaiting_dropin_jobs": [{"id": j.id, "title": j.title, "category": j.category} for j in dropin_jobs],
        "total_action_required": pending_sources + len(source_jobs) + len(final_jobs) + len(dropin_jobs),
    }


# ---------- Storage preview route (LocalObjectStorage only) ----------
@router.get("/storage/{object_key:path}")
def serve_local_object(object_key: str) -> FileResponse:
    storage = get_storage()
    if not isinstance(storage, LocalObjectStorage):
        raise HTTPException(status_code=404, detail="Local object route disabled when using S3 backend.")
    try:
        path = storage.resolve_local_path(object_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Stored object not found.")
    return FileResponse(path)


# ---------- Sources & Research Agent ----------
@router.get("/sources", response_model=list[SourceAssetOut])
def list_sources(
    category: str | None = None,
    approval_status: str | None = None,
    db: Session = Depends(get_db),
) -> list[SourceAssetOut]:
    q = db.query(SourceAsset)
    if category:
        q = q.filter_by(category=category)
    if approval_status:
        q = q.filter_by(approval_status=approval_status)
    assets = q.order_by(SourceAsset.created_at.desc()).all()
    return [_asset_out(a) for a in assets]


@router.post("/sources/research")
def run_research(req: ResearchRunRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    orch = _orch()
    try:
        out = orch.research_agent.run(
            db,
            category=req.category,
            include_local=req.include_local,
            include_pexels=req.include_pexels,
            include_unsplash=req.include_unsplash,
            max_per_provider=req.max_per_provider,
            user_attested_real=req.user_attested_real,
        )
        return out.model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sources/upload", response_model=SourceAssetOut)
async def upload_source_photo(
    file: UploadFile = File(...),
    title: str = Form(...),
    category: str = Form(...),
    photographer: str = Form("User Library"),
    license_name: str = Form("user_owned_or_licensed"),
    source_url: str = Form(""),
    attest_real_photograph: bool = Form(True),
    db: Session = Depends(get_db),
) -> SourceAssetOut:
    cfg = get_studio_config()
    if not cfg.get_category(category):
        raise HTTPException(status_code=400, detail=f"Unknown category '{category}'")
    suffix = Path(file.filename or "photo.jpg").suffix.lower()
    if suffix not in set(cfg.source_spec.allowed_extensions):
        raise HTTPException(status_code=400, detail=f"Unsupported image extension '{suffix}'")

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / f"upload{suffix}"
        with dest.open("wb") as out_f:
            shutil.copyfileobj(file.file, out_f)
        cand = RawPhotoCandidate(
            origin="manual_upload",
            local_path=dest,
            category=category,
            title=title.strip() or dest.stem,
            source_url=source_url.strip() or None,
            photographer=photographer.strip() or "User Library",
            license_name=license_name.strip() or "user_owned_or_licensed",
            usage_permitted=attest_real_photograph,
            attribution_required=False,
            is_ai_generated=False,
            is_synthetic_test_fixture=False,
            authenticity_verified=attest_real_photograph,
            authenticity_notes=(
                "Uploaded via dashboard with user attestation that it is a real photograph."
                if attest_real_photograph
                else "Uploaded without real-photograph attestation; requires verification."
            ),
        )
        asset, err = _orch().research_agent.ingest_single_file(db, dest, cand)
        if err in ("duplicate_sha256", "duplicate_perceptual_dhash") and asset:
            raise HTTPException(status_code=409, detail=f"Duplicate image detected ({err}).")
        if err or not asset:
            raise HTTPException(status_code=400, detail=err or "Image rejected.")
        db.commit()
        db.refresh(asset)
        return _asset_out(asset)


@router.post("/sources/{asset_id}/decision", response_model=SourceAssetOut)
def decide_source_asset(
    asset_id: str,
    req: SourceApprovalRequest,
    db: Session = Depends(get_db),
) -> SourceAssetOut:
    asset = db.get(SourceAsset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Source asset not found.")
    if req.decision == ApprovalDecisionType.APPROVED:
        asset.approval_status = "approved"
        asset.approved_at = utcnow()
    else:
        asset.approval_status = "rejected"
    asset.approval_notes = req.notes
    db.add(AuditEvent(
        actor=req.reviewer,
        event_type="source_asset_reviewed",
        message=f"Source asset '{asset.title}' marked {asset.approval_status}.",
        payload_json={"asset_id": asset.id, "notes": req.notes},
    ))
    db.commit()
    db.refresh(asset)
    return _asset_out(asset)


# ---------- Ambient Audio Library ----------
@router.get("/audio")
def list_ambient_audio(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    storage = get_storage()
    items = db.query(AmbientAudioAsset).order_by(AmbientAudioAsset.created_at.desc()).all()
    return [
        {
            "id": a.id,
            "title": a.title,
            "category_tags": a.category_tags,
            "duration_sec": a.duration_sec,
            "sample_rate": a.sample_rate,
            "license_name": a.license_name,
            "is_original_recording": a.is_original_recording,
            "url": storage.get_url(a.storage_key),
        }
        for a in items
    ]


@router.post("/audio/scan")
def scan_audio(db: Session = Depends(get_db)) -> dict[str, Any]:
    added = scan_ambient_audio_folder(db, get_storage())
    return {"added_count": len(added), "added_ids": [a.id for a in added]}


# ---------- Production Jobs & Master Orchestrator ----------
@router.get("/jobs", response_model=list[JobSummaryOut])
def list_jobs(status: str | None = None, db: Session = Depends(get_db)) -> list[JobSummaryOut]:
    q = db.query(ProductionJob)
    if status:
        q = q.filter_by(status=status)
    jobs = q.order_by(ProductionJob.created_at.desc()).all()
    return [_job_summary(db, j) for j in jobs]


@router.post("/jobs", response_model=JobSummaryOut)
def create_job(req: CreateJobRequest, db: Session = Depends(get_db)) -> JobSummaryOut:
    try:
        job = _orch().create_job(
            db,
            title=req.title,
            category=req.category,
            source_asset_id=req.source_asset_id,
            video_provider=req.video_provider.value,
            target_duration_sec=req.target_duration_sec,
            dry_run=req.dry_run,
            auto_advance=req.auto_advance,
        )
        return _job_summary(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs/{job_id}")
def get_job_detail(job_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    job = db.get(ProductionJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    storage = get_storage()
    asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
    runs = db.query(StageRun).filter_by(job_id=job.id).order_by(StageRun.started_at.asc()).all()
    plans = db.query(MotionPlanRecord).filter_by(job_id=job.id).order_by(MotionPlanRecord.version.desc()).all()
    gens = db.query(VideoGeneration).filter_by(job_id=job.id).order_by(VideoGeneration.created_at.desc()).all()
    qas = db.query(QualityInspection).filter_by(job_id=job.id).order_by(QualityInspection.created_at.desc()).all()
    approvals = db.query(ApprovalDecision).filter_by(job_id=job.id).order_by(ApprovalDecision.decided_at.asc()).all()
    exports = db.query(ExportBundle).filter_by(job_id=job.id).order_by(ExportBundle.version.desc()).all()

    return {
        "job": _job_summary(db, job).model_dump(mode="json"),
        "source_asset": _asset_out(asset).model_dump(mode="json") if asset else None,
        "stage_runs": [
            {
                "id": r.id,
                "stage": r.stage,
                "agent_name": r.agent_name,
                "attempt": r.attempt,
                "status": r.status,
                "input_json": r.input_json,
                "output_json": r.output_json,
                "error_message": r.error_message,
                "started_at": r.started_at.isoformat(),
                "duration_ms": r.duration_ms,
            }
            for r in runs
        ],
        "motion_plans": [
            {
                "id": p.id,
                "version": p.version,
                "planner_backend": p.planner_backend,
                "prompt_text": p.prompt_text,
                "negative_prompt_text": p.negative_prompt_text,
                "duration_sec": p.duration_sec,
                "plan_json": p.plan_json,
                "created_at": p.created_at.isoformat(),
            }
            for p in plans
        ],
        "video_generations": [
            {
                "id": g.id,
                "provider": g.provider,
                "status": g.status,
                "external_task_id": g.external_task_id,
                "width": g.width,
                "height": g.height,
                "fps": g.fps,
                "duration_sec": g.duration_sec,
                "has_audio": g.has_audio,
                "is_synthetic_test_fixture": g.is_synthetic_test_fixture,
                "normalized_url": storage.get_url(g.normalized_storage_key) if g.normalized_storage_key else None,
                "thumbnail_url": storage.get_url(g.thumbnail_storage_key) if g.thumbnail_storage_key else None,
                "error_message": g.error_message,
                "created_at": g.created_at.isoformat(),
            }
            for g in gens
        ],
        "quality_inspections": [
            {
                "id": q.id,
                "inspector_backend": q.inspector_backend,
                "passed": q.passed,
                "overall_score": q.overall_score,
                "recommended_action": q.recommended_action,
                "report_json": q.report_json,
                "created_at": q.created_at.isoformat(),
            }
            for q in qas
        ],
        "approvals": [
            {
                "id": d.id,
                "gate": d.gate,
                "decision": d.decision,
                "reviewer": d.reviewer,
                "notes": d.notes,
                "decided_at": d.decided_at.isoformat(),
            }
            for d in approvals
        ],
        "exports": [
            {
                "id": e.id,
                "version": e.version,
                "platforms": e.platforms,
                "zip_url": storage.get_url(e.zip_storage_key),
                "local_export_dir": e.local_export_dir,
                "sha256": e.sha256,
                "manifest_json": e.manifest_json,
                "created_at": e.created_at.isoformat(),
            }
            for e in exports
        ],
    }


@router.post("/jobs/{job_id}/source-approval", response_model=JobSummaryOut)
def job_source_approval(
    job_id: str,
    req: GateDecisionRequest,
    db: Session = Depends(get_db),
) -> JobSummaryOut:
    try:
        job = _orch().record_source_approval(db, job_id, req.decision, notes=req.notes, reviewer=req.reviewer)
        return _job_summary(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/upload-clip", response_model=JobSummaryOut)
async def upload_manual_clip(
    job_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> JobSummaryOut:
    job = db.get(ProductionJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    suffix = Path(file.filename or "clip.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm"}:
        raise HTTPException(status_code=400, detail=f"Unsupported video extension '{suffix}'.")

    settings = get_settings()
    if job.video_provider == 'google_flow':
        # The upload is fully received before it is admitted to the Flow queue.
        with tempfile.TemporaryDirectory() as directory:
            filename = Path((file.filename or 'clip.mp4').replace('\\', '/')).name
            uploaded = Path(directory) / filename
            with uploaded.open('wb') as stream:
                shutil.copyfileobj(file.file, stream)
            try:
                queue_flow_clip(db, settings, job_id, uploaded, received_upload=True)
            except (ValueError, OSError, TimeoutError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        job = await run_in_threadpool(_orch().advance_until_gate, db, job_id)
        return _job_summary(db, job)

    dropin_dir = settings.resolve_path(settings.manual_clips_dir)
    dropin_dir.mkdir(parents=True, exist_ok=True)
    dest = dropin_dir / f"{job.id}{suffix}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    job = _orch().retry_job(
        db,
        job.id,
        from_stage=WorkflowStage.VIDEO_GENERATION.value,
        video_provider="manual",
        notes=f"Uploaded manual clip {dest.name}",
    )
    return _job_summary(db, job)


@router.post("/jobs/{job_id}/human-approval", response_model=JobSummaryOut)
def job_human_approval(
    job_id: str,
    req: GateDecisionRequest,
    db: Session = Depends(get_db),
) -> JobSummaryOut:
    try:
        job = _orch().record_human_approval(db, job_id, req.decision, notes=req.notes, reviewer=req.reviewer)
        return _job_summary(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/retry", response_model=JobSummaryOut)
def retry_job(
    job_id: str,
    req: RetryJobRequest,
    db: Session = Depends(get_db),
) -> JobSummaryOut:
    try:
        job = _orch().retry_job(
            db,
            job_id,
            from_stage=req.from_stage,
            video_provider=req.video_provider.value if req.video_provider else None,
            notes=req.notes,
        )
        return _job_summary(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/advance", response_model=JobSummaryOut)
def advance_job(job_id: str, db: Session = Depends(get_db)) -> JobSummaryOut:
    try:
        job = _orch().advance_until_gate(db, job_id)
        return _job_summary(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/exports")
def list_exports(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    storage = get_storage()
    bundles = db.query(ExportBundle).order_by(ExportBundle.created_at.desc()).all()
    return [
        {
            "id": b.id,
            "job_id": b.job_id,
            "version": b.version,
            "platforms": b.platforms,
            "zip_url": storage.get_url(b.zip_storage_key) if b.integrity_status != "invalid" else None,
            "integrity_status": b.integrity_status or "legacy_unverified",
            "local_export_dir": b.local_export_dir,
            "sha256": b.sha256,
            "title": (b.manifest_json or {}).get("title"),
            "is_synthetic_test_fixture": ((b.manifest_json or {}).get("video") or {}).get("is_synthetic_test_fixture", False),
            "auto_published": False,
            "created_at": b.created_at.isoformat(),
        }
        for b in bundles
    ]


@router.get("/audit")
def list_audit_events(limit: int = 80, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    events = (
        db.query(AuditEvent)
        .order_by(AuditEvent.created_at.desc())
        .limit(min(limit, 300))
        .all()
    )
    return [
        {
            "id": e.id,
            "job_id": e.job_id,
            "actor": e.actor,
            "event_type": e.event_type,
            "message": e.message,
            "payload_json": e.payload_json,
            "created_at": e.created_at.isoformat(),
        }
        for e in events
    ]
