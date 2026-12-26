"""Durable, explicitly confirmed Agent 5 publishing and performance workflow."""
from __future__ import annotations

import hashlib
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    AuditEvent, FinalVideoApproval, FinalVideoVariant, MetricObservation, SoundRecommendation, VideoGeneration,
    OAuthFlowState, PublishingMonitorTask, PublishingRecord, SocialAccount,
)
from app.providers.publishing.adapters import ProviderFailure, adapter_for
from app.services.token_vault import TokenVault
from app.storage.base import ObjectStorage

PLATFORM_ADAPTER = {
    "tiktok": "tiktok", "instagram_reels": "instagram", "youtube_shorts": "youtube",
}
PLATFORM_LABEL = {"tiktok": "TikTok", "instagram_reels": "Instagram Reels", "youtube_shorts": "YouTube Shorts"}
WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(hours=24),
           "7d": timedelta(days=7), "30d": timedelta(days=30)}


class PublishingError(ValueError):
    pass


class PublishingPerformanceAgent:
    """Platform publishing and analytics, tied to approved Agent 4 checksums."""

    def __init__(self, settings: Settings, storage: ObjectStorage, *, client=None, vault=TokenVault):
        self.settings = settings
        self.storage = storage
        self.client = client
        self.vault = vault

    @staticmethod
    def _adapter_platform(platform: str) -> str:
        try:
            return PLATFORM_ADAPTER[platform]
        except KeyError as exc:
            raise PublishingError(f"Unsupported publishing platform: {platform}") from exc

    def _adapter(self, platform: str):
        return adapter_for(self._adapter_platform(platform), self.settings, self.client)

    def oauth_start(self, db: Session, platform: str) -> str:
        adapter_platform = self._adapter_platform(platform)
        configured = {
            "tiktok": bool(self.settings.tiktok_client_key and self.settings.tiktok_client_secret),
            "instagram": bool(self.settings.instagram_app_id and self.settings.instagram_app_secret),
            "youtube": bool(self.settings.youtube_client_id and self.settings.youtube_client_secret),
        }
        if not configured[adapter_platform]:
            raise PublishingError(f"{PLATFORM_LABEL[platform]} OAuth credentials are not configured.")
        raw_state = secrets.token_urlsafe(36)
        db.query(OAuthFlowState).filter(OAuthFlowState.expires_at < utcnow()).delete(synchronize_session=False)
        db.add(OAuthFlowState(platform=adapter_platform,
                              state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
                              expires_at=utcnow() + timedelta(minutes=10)))
        db.commit()
        return self._adapter(platform).authorization_url(raw_state)

    def oauth_callback(self, db: Session, platform: str, state: str, code: str) -> SocialAccount:
        adapter_platform = self._adapter_platform(platform)
        digest = hashlib.sha256(state.encode()).hexdigest()
        flow = db.query(OAuthFlowState).filter_by(platform=adapter_platform, state_hash=digest).first()
        now = utcnow()
        if not flow or flow.consumed_at or _aware(flow.expires_at) <= _aware(now):
            raise PublishingError("This account connection link expired or was already used. Start a new connection.")
        flow.consumed_at = now
        db.flush()
        try:
            tokens = self._adapter(platform).exchange(code)
            if not tokens.account_id:
                raise PublishingError("The platform did not identify the connected account.")
            access = self.vault.seal(tokens.access_token)
            refresh_value = tokens.refresh_token
            if adapter_platform == "instagram" and not refresh_value:
                refresh_value = tokens.access_token  # Instagram long-lived tokens refresh with themselves.
            refresh = self.vault.seal(refresh_value) if refresh_value else None
        except Exception:
            db.commit()  # state remains consumed after provider errors
            raise
        account = db.query(SocialAccount).filter_by(
            platform=adapter_platform, platform_account_id=tokens.account_id
        ).first()
        if not account:
            account = SocialAccount(platform=adapter_platform, platform_account_id=tokens.account_id)
            db.add(account)
        account.account_name = tokens.account_name or PLATFORM_LABEL[platform]
        account.account_url = (tokens.profile or {}).get("url")
        account.status = "connected"
        account.scopes_json = list(dict.fromkeys(tokens.scopes or []))
        account.permission_status = self._permission_status(adapter_platform, account.scopes_json)
        account.access_token_encrypted = access
        account.refresh_token_encrypted = refresh
        account.token_expires_at = _expiry(tokens.expires_in)
        account.refresh_expires_at = _expiry(tokens.refresh_expires_in)
        account.profile_json = tokens.profile or {}
        account.last_error = None
        account.updated_at = now
        db.commit()
        db.refresh(account)
        return account

    @staticmethod
    def _permission_status(platform: str, scopes: list[str]) -> str:
        required = {
            "tiktok": {"video.publish", "video.upload"},
            "instagram": {"instagram_business_basic", "instagram_business_content_publishing"},
            "youtube": {"https://www.googleapis.com/auth/youtube.upload"},
        }[platform]
        if platform == "tiktok":
            return "ready" if set(scopes) & required else "partial"
        return "ready" if required.issubset(set(scopes)) else "partial"

    def accounts(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(SocialAccount).order_by(SocialAccount.platform, SocialAccount.account_name).all()
        result = []
        now = utcnow()
        for account in rows:
            expired = bool(account.token_expires_at and _aware(account.token_expires_at) <= _aware(now))
            result.append({"id": account.id, "platform": account.platform, "account_name": account.account_name,
                           "account_url": account.account_url, "status": "expired" if expired else account.status,
                           "permission_status": account.permission_status, "scopes": account.scopes_json or [],
                           "token_expires_at": account.token_expires_at, "last_error": account.last_error})
        return result

    def disconnect(self, db: Session, account_id: str) -> None:
        account = db.get(SocialAccount, account_id)
        if not account:
            raise PublishingError("Connected account was not found.")
        account.status = "disconnected"
        account.access_token_encrypted = None
        account.refresh_token_encrypted = None
        account.last_error = None
        account.updated_at = utcnow()
        db.commit()

    def _approved_variant(self, db: Session, variant_id: str, platform: str) -> tuple[FinalVideoVariant, FinalVideoApproval]:
        variant = db.get(FinalVideoVariant, variant_id)
        if not variant or variant.platform != platform:
            raise PublishingError("Choose the Agent 4 final video variant for this platform.")
        source_video = db.get(VideoGeneration, variant.video_generation_id)
        if source_video and source_video.is_synthetic_test_fixture:
            raise PublishingError("Synthetic test videos cannot be published.")
        approval = db.query(FinalVideoApproval).filter_by(
            final_video_variant_id=variant.id, decision="approved",
            final_video_sha256=variant.final_video_sha256,
        ).order_by(FinalVideoApproval.decided_at.desc()).first()
        if not approval:
            raise PublishingError("This exact Agent 4 video does not have a valid user approval.")
        if platform not in (variant.legal_platforms or []):
            raise PublishingError("The recorded sound rights do not permit this platform.")
        if not self.storage.exists(variant.final_video_storage_key):
            raise PublishingError("The approved final video file is missing from storage.")
        digest = _storage_sha256(self.storage, variant.final_video_storage_key)
        if digest != variant.final_video_sha256 or approval.final_video_sha256 != digest:
            raise PublishingError("The stored video checksum no longer matches its Agent 4 approval.")
        return variant, approval

    def create_preview(self, db: Session, *, variant_id: str, platform: str, mode: str = "direct",
                       title: str = "", description: str = "", hashtags: list[str] | None = None,
                       scheduled_at: datetime | None = None, scheduled_timezone: str | None = None,
                       privacy_status: str | None = None, interaction_settings: dict | None = None,
                       social_account_id: str | None = None) -> PublishingRecord:
        if mode not in {"direct", "draft", "scheduled"}:
            raise PublishingError("Choose direct, draft, or scheduled publishing.")
        if mode == "draft" and platform != "tiktok":
            raise PublishingError("Only TikTok offers the configured upload-to-inbox draft handoff.")
        variant, _ = self._approved_variant(db, variant_id, platform)
        account = db.get(SocialAccount, social_account_id) if social_account_id else None
        if social_account_id and (not account or account.platform != self._adapter_platform(platform)
                                  or account.status != "connected"):
            raise PublishingError("Choose a connected account for the selected platform.")
        if mode == "scheduled" and not scheduled_at:
            raise PublishingError("A scheduled post needs a publication date and time.")
        if scheduled_at and _aware(scheduled_at) <= _aware(utcnow()):
            raise PublishingError("Choose a future publication time.")
        existing = db.query(PublishingRecord).filter_by(final_video_variant_id=variant.id, platform=platform).first()
        if existing:
            if existing.status == "preview" and not existing.user_confirmed_at:
                # Unconfirmed preview content may be updated without creating duplicate production records.
                existing.mode, existing.title = mode, title.strip()
                existing.description = description.strip()
                existing.hashtags_json = _clean_tags(hashtags or [])
                existing.scheduled_at, existing.scheduled_timezone = scheduled_at, scheduled_timezone
                existing.privacy_status = privacy_status
                existing.interaction_settings_json = interaction_settings or {}
                existing.social_account_id = social_account_id
                existing.updated_at = utcnow()
                db.commit(); db.refresh(existing)
                return existing
            raise PublishingError(f"This approved video already has a publishing record ({existing.status}).")
        key_data = f"{variant.id}|{platform}|{variant.final_video_sha256}"
        record = PublishingRecord(
            final_video_variant_id=variant.id, job_id=variant.job_id, platform=platform,
            mode=mode, status="preview", final_video_sha256=variant.final_video_sha256,
            idempotency_key=hashlib.sha256(key_data.encode()).hexdigest(), title=title.strip(),
            description=description.strip(), hashtags_json=_clean_tags(hashtags or []),
            scheduled_at=scheduled_at, scheduled_timezone=scheduled_timezone, privacy_status=privacy_status,
            interaction_settings_json=interaction_settings or {},
            social_account_id=social_account_id,
        )
        db.add(record)
        db.commit(); db.refresh(record)
        return record

    def confirm(self, db: Session, record_id: str, *, confirmed: bool) -> PublishingRecord:
        if confirmed is not True:
            raise PublishingError("Publishing requires explicit user confirmation.")
        record = db.get(PublishingRecord, record_id)
        if not record:
            raise PublishingError("Publishing preview was not found.")
        variant, _ = self._approved_variant(db, record.final_video_variant_id, record.platform)
        if variant.final_video_sha256 != record.final_video_sha256:
            raise PublishingError("The approved video changed after preview. Create a new preview.")
        if record.user_confirmed_at:
            raise PublishingError("This post already has a confirmation and cannot be published twice.")
        account = self._get_usable_account(db, record)
        if not account:
            record.user_confirmed_at = utcnow()
            record.status = "manual_handoff"
            record.last_error = self._manual_reason(record.platform)
            record.updated_at = utcnow()
            db.commit(); db.refresh(record)
            return record
        record.social_account_id = account.id
        record.user_confirmed_at = utcnow()
        if record.mode == "scheduled" and record.platform != "youtube_shorts":
            record.status = "scheduled_local"
            record.updated_at = utcnow()
            db.commit(); db.refresh(record)
            return record
        record.status = "publishing"
        record.attempt_count += 1
        record.updated_at = utcnow()
        db.commit()
        return self._perform(record.id)

    def retry(self, db: Session, record_id: str, *, confirmed: bool) -> PublishingRecord:
        record = db.get(PublishingRecord, record_id)
        if not record or record.status != "failed_safe_retry":
            raise PublishingError("Only a provider-confirmed safe failure can be retried.")
        if not confirmed:
            raise PublishingError("Retry requires explicit confirmation.")
        account = self._get_usable_account(db, record)
        if not account:
            raise PublishingError("Reconnect an eligible account before retrying.")
        record.status = "publishing"
        record.last_error = None
        record.attempt_count += 1
        record.updated_at = utcnow()
        db.commit()
        return self._perform(record.id)

    def reschedule(self, db: Session, record_id: str, *, scheduled_at: datetime,
                   scheduled_timezone: str, confirmed: bool) -> PublishingRecord:
        record = db.get(PublishingRecord, record_id)
        if not record or record.status != "needs_reconfirmation" or record.mode != "scheduled":
            raise PublishingError("Only an overdue local schedule can be rescheduled.")
        if not confirmed:
            raise PublishingError("A new publication time requires explicit confirmation.")
        if _aware(scheduled_at) <= _aware(utcnow()):
            raise PublishingError("Choose a future publication time.")
        previous = record.scheduled_at
        record.scheduled_at = scheduled_at
        record.scheduled_timezone = scheduled_timezone
        record.user_confirmed_at = utcnow()
        record.status = "scheduled_local"
        record.last_error = None
        record.updated_at = utcnow()
        db.add(AuditEvent(job_id=record.job_id, actor="human", event_type="publishing_rescheduled",
                          message=f"Overdue {record.platform} post received a new explicit schedule confirmation.",
                          payload_json={"publishing_record_id": record.id,
                                        "previous_schedule": previous.isoformat() if previous else None,
                                        "new_schedule": scheduled_at.isoformat(),
                                        "timezone": scheduled_timezone,
                                        "video_sha256": record.final_video_sha256}))
        db.commit(); db.refresh(record)
        return record

    def _get_usable_account(self, db: Session, record: PublishingRecord) -> SocialAccount | None:
        adapter_platform = self._adapter_platform(record.platform)
        account = (db.get(SocialAccount, record.social_account_id) if record.social_account_id else
                   db.query(SocialAccount).filter_by(platform=adapter_platform, status="connected")
                   .order_by(SocialAccount.updated_at.desc()).first())
        if not account or account.status != "connected" or not account.access_token_encrypted:
            return None
        required_config = {
            "tiktok": self.settings.tiktok_content_posting_enabled,
            "instagram": self.settings.instagram_content_publishing_enabled,
            "youtube": True,
        }[adapter_platform]
        if not required_config:
            return None
        required_scope = {
            "tiktok": "video.upload" if record.mode == "draft" else "video.publish",
            "instagram": "instagram_business_content_publishing",
            "youtube": "https://www.googleapis.com/auth/youtube.upload",
        }[adapter_platform]
        if required_scope not in (account.scopes_json or []):
            return None
        if (adapter_platform == "tiktok" and record.mode != "draft"
                and not self.settings.tiktok_direct_post_audited
                and record.privacy_status != "SELF_ONLY"):
            return None
        if account.token_expires_at and _aware(account.token_expires_at) <= _aware(utcnow()) + timedelta(minutes=2):
            if account.refresh_expires_at and _aware(account.refresh_expires_at) <= _aware(utcnow()):
                account.status = "expired"
                account.last_error = "The platform refresh credential expired. Reconnect this account."
                db.commit()
                return None
            if not account.refresh_token_encrypted:
                account.status = "expired"
                account.last_error = "Access token expired and no refresh credential is available. Reconnect this account."
                db.commit()
                return None
            try:
                old_refresh = self.vault.open(account.refresh_token_encrypted)
                token = self._adapter(record.platform).refresh(old_refresh)
                account.access_token_encrypted = self.vault.seal(token.access_token)
                if token.refresh_token:
                    account.refresh_token_encrypted = self.vault.seal(token.refresh_token)
                elif adapter_platform == "instagram":
                    account.refresh_token_encrypted = self.vault.seal(token.access_token)
                account.token_expires_at = _expiry(token.expires_in)
                if token.scopes:
                    account.scopes_json = token.scopes
                account.status = "connected"
                account.last_error = None
                db.commit()
            except Exception as exc:
                account.status = "expired"
                account.last_error = str(exc)
                db.commit()
                return None
        return account

    def _perform(self, record_id: str) -> PublishingRecord:
        with self._session() as db:
            record = db.get(PublishingRecord, record_id)
            account = db.get(SocialAccount, record.social_account_id) if record else None
            if not record or not account:
                raise PublishingError("Publishing record or connected account is missing.")
            variant, _ = self._approved_variant(db, record.final_video_variant_id, record.platform)
            token = self.vault.open(account.access_token_encrypted or "")
            temp_dir = Path(tempfile.mkdtemp(prefix="nature-studio-publish-"))
            video_path = temp_dir / "approved-final.mp4"
            try:
                self.storage.get_to_path(variant.final_video_storage_key, video_path)
                if _file_sha256(video_path) != record.final_video_sha256:
                    raise PublishingError("Downloaded video checksum failed; the upload was stopped.")
                result = self._adapter(record.platform).publish(record, video_path, account, token)
            except ProviderFailure as exc:
                record = db.get(PublishingRecord, record_id)
                record.last_error = str(exc)
                record.status = "reconciliation_required" if exc.reconciliation_required else (
                    "failed_safe_retry" if exc.safe_to_retry else "failed")
                record.updated_at = utcnow()
                db.commit()
                return record
            except Exception as exc:
                record = db.get(PublishingRecord, record_id)
                record.last_error = str(exc)
                record.status = "reconciliation_required"
                record.updated_at = utcnow()
                db.commit()
                return record
            finally:
                try:
                    video_path.unlink(missing_ok=True)
                    temp_dir.rmdir()
                except OSError:
                    pass
            record = db.get(PublishingRecord, record_id)
            self._apply_provider_result(db, record, result)
            db.commit(); db.refresh(record)
            return record

    @staticmethod
    def _apply_provider_result(db: Session, record: PublishingRecord, result: dict[str, Any]) -> None:
        status = result.get("status")
        if status not in {"processing", "draft_uploaded", "published", "uploaded_private", "scheduled_remote",
                          "reconciliation_required"}:
            record.status = "reconciliation_required"
            record.last_error = "The platform returned an unsupported publication status."
            return
        record.status = status
        record.platform_post_id = str(result["post_id"]) if result.get("post_id") else record.platform_post_id
        record.remote_publish_id = str(result["remote_publish_id"]) if result.get("remote_publish_id") else record.remote_publish_id
        record.platform_post_url = result.get("url") or record.platform_post_url
        record.provider_result_json = result.get("provider_result") or {}
        record.last_error = result.get("error")
        record.updated_at = utcnow()
        if status == "published":
            if not record.platform_post_id:
                record.status = "reconciliation_required"
                record.last_error = "The provider did not return a post ID."
                return
            record.published_at = utcnow()
            for key, delta in WINDOWS.items():
                existing = db.query(PublishingMonitorTask).filter_by(
                    publishing_record_id=record.id, window_key=key).first()
                if not existing:
                    db.add(PublishingMonitorTask(publishing_record_id=record.id, window_key=key,
                                                 due_at=record.published_at + delta,
                                                 next_attempt_at=record.published_at + delta))

    def recover_after_restart(self, db: Session) -> dict[str, int]:
        now = utcnow()
        ambiguous = db.query(PublishingRecord).filter_by(status="publishing").all()
        for row in ambiguous:
            row.status = "reconciliation_required"
            row.last_error = "Studio restarted during a provider request. Check the platform before taking action; automatic retry is disabled."
            row.updated_at = now
        overdue = db.query(PublishingRecord).filter_by(status="scheduled_local").all()
        count = 0
        for row in overdue:
            if row.scheduled_at and _aware(row.scheduled_at) <= _aware(now):
                row.status = "needs_reconfirmation"
                row.last_error = "This local schedule became overdue while Studio was closed. Confirm a new publication time."
                row.updated_at = now
                count += 1
        db.commit()
        return {"ambiguous": len(ambiguous), "overdue": count}

    def tick(self, db: Session) -> None:
        now = utcnow()
        due = db.query(PublishingRecord).filter_by(status="scheduled_local").all()
        for record in due:
            if record.scheduled_at and _aware(record.scheduled_at) <= _aware(now):
                account = self._get_usable_account(db, record)
                if not account:
                    record.status = "manual_handoff"
                    record.last_error = self._manual_reason(record.platform)
                    record.updated_at = now
                    db.commit()
                    continue
                record.social_account_id = account.id
                record.status = "publishing"
                record.attempt_count += 1
                record.updated_at = now
                db.commit()
                self._perform(record.id)
        # Poll only after a small delay to keep worker ticks local and bounded.
        pollable = db.query(PublishingRecord).filter(PublishingRecord.status.in_(["processing", "scheduled_remote"])).all()
        for record in pollable:
            if (_aware(now) - _aware(record.updated_at)).total_seconds() < 30:
                continue
            self._poll(record.id)
        self._collect_due_metrics(db, now)

    def _poll(self, record_id: str) -> None:
        with self._session() as db:
            record = db.get(PublishingRecord, record_id)
            account = db.get(SocialAccount, record.social_account_id) if record and record.social_account_id else None
            if not record or not account or not account.access_token_encrypted:
                return
            try:
                result = self._adapter(record.platform).poll_publication(
                    record, account, self.vault.open(account.access_token_encrypted))
                self._apply_provider_result(db, record, result)
            except ProviderFailure as exc:
                record.last_error = str(exc)
                if exc.reconciliation_required:
                    record.status = "reconciliation_required"
                record.updated_at = utcnow()
            db.commit()

    def _collect_due_metrics(self, db: Session, now: datetime) -> None:
        tasks = db.query(PublishingMonitorTask).filter(
            PublishingMonitorTask.status.in_(["pending", "delayed"]),
            PublishingMonitorTask.next_attempt_at <= now,
        ).limit(4).all()
        for task in tasks:
            record = db.get(PublishingRecord, task.publishing_record_id)
            account = db.get(SocialAccount, record.social_account_id) if record and record.social_account_id else None
            if not record or record.status != "published" or not account or not account.access_token_encrypted:
                reason = "The connected account or confirmed platform post is unavailable; no metric API call was made."
                if record and task and record.status == "published":
                    unavailable = {key: reason for key in ("views", "likes", "comments", "shares", "saves",
                                                               "watch_time", "average_watch_duration", "audience_retention")}
                    db.add(MetricObservation(publishing_record_id=record.id, monitor_task_id=task.id,
                                             platform=record.platform, window_key=task.window_key,
                                             source="account_or_post_unavailable", status="unavailable",
                                             metrics_json={}, unavailable_metrics_json=unavailable))
                task.status = "unavailable"
                task.last_error = reason
                task.completed_at = now
                db.commit()
                continue
            try:
                metrics = self._adapter(record.platform).collect_metrics(
                    record, account, self.vault.open(account.access_token_encrypted))
                observation = MetricObservation(
                    publishing_record_id=record.id, monitor_task_id=task.id, platform=record.platform,
                    window_key=task.window_key, source=metrics.source,
                    status="delayed" if metrics.delayed else ("partial" if metrics.unavailable else "complete"),
                    metrics_json=metrics.metrics, unavailable_metrics_json=metrics.unavailable,
                    reporting_period_end=metrics.reporting_period_end,
                )
                db.add(observation)
                task.attempt_count += 1
                if metrics.delayed and task.attempt_count < 6:
                    task.status = "delayed"
                    task.next_attempt_at = now + timedelta(hours=1)
                    task.last_error = "Platform metrics are delayed; the dashboard labels them as unavailable until returned."
                else:
                    task.status = "complete" if metrics.metrics else "unavailable"
                    task.completed_at = now
                    task.last_error = None
                db.commit()
            except ProviderFailure as exc:
                task.attempt_count += 1
                task.last_error = str(exc)
                if exc.safe_to_retry and task.attempt_count < 6:
                    task.status = "delayed"
                    task.next_attempt_at = now + timedelta(hours=1)
                    observation_status = "delayed"
                else:
                    task.status = "unavailable"
                    task.completed_at = now
                    observation_status = "unavailable"
                db.add(MetricObservation(publishing_record_id=record.id, monitor_task_id=task.id,
                                         platform=record.platform, window_key=task.window_key,
                                         source="official_platform_api_error", status=observation_status,
                                         metrics_json={}, unavailable_metrics_json={
                                             "all_metrics": str(exc)}))
                db.commit()

    @staticmethod
    def _manual_reason(platform: str) -> str:
        return (f"{PLATFORM_LABEL.get(platform, platform)} account permissions, approved app access, or public media hosting are unavailable. "
                "The approved video is ready for manual upload; no platform status is claimed.")

    def manual_handoff_url(self, platform: str) -> str:
        return {"tiktok": "https://www.tiktok.com/upload", "instagram_reels": "https://www.instagram.com/",
                "youtube_shorts": "https://studio.youtube.com/"}.get(platform, "")

    def queue(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(PublishingRecord).order_by(PublishingRecord.created_at.desc()).all()
        result = []
        for row in rows:
            variant = db.get(FinalVideoVariant, row.final_video_variant_id)
            account = db.get(SocialAccount, row.social_account_id) if row.social_account_id else None
            result.append({"id": row.id, "variant_id": row.final_video_variant_id, "job_id": row.job_id,
                           "platform": row.platform, "mode": row.mode, "status": row.status,
                           "title": row.title, "description": row.description,
                           "scheduled_at": row.scheduled_at, "scheduled_timezone": row.scheduled_timezone,
                           "account_name": account.account_name if account else None,
                           "video_sha256": row.final_video_sha256, "post_id": row.platform_post_id,
                           "post_url": row.platform_post_url, "last_error": row.last_error,
                           "handoff_url": self.manual_handoff_url(row.platform) if row.status == "manual_handoff" else None,
                           "storage_key": variant.final_video_storage_key if variant else None,
                           "created_at": row.created_at, "published_at": row.published_at})
        return result

    def eligible_variants(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(FinalVideoVariant).join(
            FinalVideoApproval, FinalVideoApproval.final_video_variant_id == FinalVideoVariant.id
        ).filter(FinalVideoApproval.decision == "approved",
                  FinalVideoApproval.final_video_sha256 == FinalVideoVariant.final_video_sha256).all()
        result = []
        for variant in rows:
            if variant.platform not in (variant.legal_platforms or []) or not self.storage.exists(variant.final_video_storage_key):
                continue
            job = variant.job
            edit = variant.edit_record
            sound = db.get(SoundRecommendation, variant.sound_recommendation_id)
            project = job.project if job else None
            result.append({"id": variant.id, "job_id": variant.job_id, "project_id": job.project_id if job else None,
                           "project_name": project.title if project else (job.title if job else "Nature video"),
                           "platform": variant.platform,
                           "checksum": variant.final_video_sha256, "storage_key": variant.final_video_storage_key,
                           "duration_sec": variant.duration_sec, "width": variant.width, "height": variant.height,
                           "status": variant.status, "rights_basis": variant.rights_basis,
                           "license": variant.license_metadata_json or {},
                           "sound_name": sound.sound_name if sound else "Unknown sound",
                           "sound_creator": sound.creator if sound else "Unknown creator",
                           "sound_source_url": sound.original_source_url if sound else None,
                           "sound_license": sound.license_name if sound else "Unknown license",
                           "legal_platforms": variant.legal_platforms or [], "edit_id": edit.id if edit else None})
        return result

    def performance(self, db: Session) -> dict[str, Any]:
        observations = db.query(MetricObservation).order_by(MetricObservation.observed_at.desc()).all()
        posts = {post.id: post for post in db.query(PublishingRecord).filter_by(status="published").all()}
        history = []
        for row in observations:
            post = posts.get(row.publishing_record_id)
            history.append({"post_id": row.publishing_record_id, "title": post.title if post else "",
                            "platform": row.platform, "window": row.window_key, "status": row.status,
                            "metrics": row.metrics_json or {}, "unavailable": row.unavailable_metrics_json or {},
                            "source": row.source, "observed_at": row.observed_at,
                            "reporting_period_end": row.reporting_period_end,
                            "platform_post_id": post.platform_post_id if post else None})
        recommendations = self._recommendations(db, observations, posts)
        return {"observations": history, "recommendations": recommendations}

    @staticmethod
    def _recommendations(db: Session, observations, posts) -> list[str]:
        # Derive only from actual comparable observations, and report a sample threshold.
        complete = [row for row in observations if row.status == "complete" and row.window_key == "7d"
                    and row.publishing_record_id in posts and isinstance((row.metrics_json or {}).get("views"), (int, float))]
        if len(complete) < 3:
            return [f"Not enough actual 7-day view data for a publishing recommendation ({len(complete)}/3 posts)."]
        by_platform: dict[str, list[int]] = {}
        for row in complete:
            by_platform.setdefault(row.platform, []).append(int(row.metrics_json["views"]))
        top = max(by_platform, key=lambda key: sum(by_platform[key]) / len(by_platform[key]))
        avg = sum(by_platform[top]) / len(by_platform[top])
        return [f"Across {len(by_platform[top])} posts with complete 7-day data, {PLATFORM_LABEL.get(top, top)} averaged {avg:.0f} views. This is descriptive history, not a forecast."]

    def _session(self):
        from app.db.session import get_session_factory
        return get_session_factory()()


def _storage_sha256(storage: ObjectStorage, key: str) -> str:
    with tempfile.TemporaryDirectory(prefix="nature-studio-check-") as temp:
        path = storage.get_to_path(key, Path(temp) / "video.bin")
        return _file_sha256(path)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _clean_tags(tags: list[str]) -> list[str]:
    return list(dict.fromkeys(str(tag).strip().lstrip("#")[:64] for tag in tags if str(tag).strip()))[:30]


def _expiry(seconds: int | None) -> datetime | None:
    return utcnow() + timedelta(seconds=seconds) if seconds else None


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
