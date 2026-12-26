"""Official OAuth, publishing, and analytics adapters for TikTok, Instagram, and YouTube."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import Settings


class ProviderFailure(RuntimeError):
    def __init__(self, message: str, *, safe_to_retry: bool = False, reconciliation_required: bool = False):
        super().__init__(message)
        self.safe_to_retry = safe_to_retry
        self.reconciliation_required = reconciliation_required


@dataclass
class OAuthTokens:
    access_token: str
    refresh_token: str | None
    expires_in: int | None
    refresh_expires_in: int | None
    scopes: list[str]
    account_id: str
    account_name: str
    profile: dict[str, Any]


@dataclass
class MetricsResult:
    source: str
    metrics: dict[str, int | float]
    unavailable: dict[str, str]
    delayed: bool = False
    reporting_period_end: datetime | None = None


class PlatformAdapter:
    platform = ""
    auth_url = ""
    token_url = ""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.settings = settings
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=httpx.Timeout(45.0, connect=8.0), follow_redirects=False)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()
            self._owns_client = False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _json(self, response: httpx.Response, *, safe_to_retry: bool = False, uncertain: bool = False) -> dict[str, Any]:
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code < 200 or response.status_code >= 300:
            message = _safe_message(payload, response.status_code)
            raise ProviderFailure(message, safe_to_retry=safe_to_retry, reconciliation_required=uncertain)
        return payload if isinstance(payload, dict) else {}

    def authorization_url(self, state: str) -> str:
        raise NotImplementedError

    def exchange(self, code: str) -> OAuthTokens:
        raise NotImplementedError

    def refresh(self, refresh_token: str) -> OAuthTokens:
        raise NotImplementedError

    def profile(self, access_token: str) -> dict[str, Any]:
        raise NotImplementedError

    def publish(self, record, video_path: Path, account, access_token: str) -> dict[str, Any]:
        raise NotImplementedError

    def poll_publication(self, record, account, access_token: str) -> dict[str, Any]:
        return {"status": record.status, "post_id": record.platform_post_id, "url": record.platform_post_url}

    def collect_metrics(self, record, account, access_token: str) -> MetricsResult:
        raise NotImplementedError


class TikTokAdapter(PlatformAdapter):
    platform = "tiktok"
    auth_url = "https://www.tiktok.com/v2/auth/authorize/"
    token_url = "https://open.tiktokapis.com/v2/oauth/token/"
    api_root = "https://open.tiktokapis.com/v2"
    required_scopes = {"user.info.basic"}
    publish_scopes = {"video.publish", "video.upload"}
    metrics_scopes = {"video.list"}

    def authorization_url(self, state: str) -> str:
        scopes = "user.info.basic,video.publish,video.upload,video.list,user.info.stats"
        query = urlencode({
            "client_key": self.settings.tiktok_client_key,
            "response_type": "code", "scope": scopes,
            "redirect_uri": self.settings.tiktok_oauth_redirect_uri, "state": state,
        })
        return f"{self.auth_url}?{query}"

    def exchange(self, code: str) -> OAuthTokens:
        if not self.settings.tiktok_client_key or not self.settings.tiktok_client_secret:
            raise ProviderFailure("TikTok developer client credentials are not configured.")
        response = self.client.post(self.token_url, data={
            "client_key": self.settings.tiktok_client_key,
            "client_secret": self.settings.tiktok_client_secret,
            "code": code, "grant_type": "authorization_code",
            "redirect_uri": self.settings.tiktok_oauth_redirect_uri,
        })
        payload = self._json(response, safe_to_retry=True)
        if payload.get("error") not in (None, "", "ok"):
            raise ProviderFailure(str(payload.get("error_description") or payload.get("error")), safe_to_retry=True)
        data = payload.get("data") or payload
        access = str(data.get("access_token") or "")
        if not access:
            raise ProviderFailure("TikTok did not return an access token.", safe_to_retry=True)
        profile = self.profile(access)
        scopes = _split_scopes(data.get("scope"))
        return OAuthTokens(access, data.get("refresh_token"), _int(data.get("expires_in")),
                           _int(data.get("refresh_expires_in")), scopes,
                           str(profile.get("open_id") or data.get("open_id") or ""),
                           str(profile.get("display_name") or "TikTok account"), profile)

    def refresh(self, refresh_token: str) -> OAuthTokens:
        response = self.client.post(self.token_url, data={
            "client_key": self.settings.tiktok_client_key,
            "client_secret": self.settings.tiktok_client_secret,
            "grant_type": "refresh_token", "refresh_token": refresh_token,
        })
        payload = self._json(response, safe_to_retry=True)
        if payload.get("error") not in (None, "", "ok"):
            raise ProviderFailure("TikTok token refresh failed: " + str(payload.get("error")), safe_to_retry=True)
        data = payload.get("data") or payload
        profile = self.profile(str(data.get("access_token") or ""))
        return OAuthTokens(str(data.get("access_token") or ""), data.get("refresh_token") or refresh_token,
                           _int(data.get("expires_in")), _int(data.get("refresh_expires_in")),
                           _split_scopes(data.get("scope")), str(profile.get("open_id") or ""),
                           str(profile.get("display_name") or "TikTok account"), profile)

    def profile(self, access_token: str) -> dict[str, Any]:
        response = self.client.get(f"{self.api_root}/user/info/", params={"fields": "open_id,display_name,avatar_url"},
                                   headers={"Authorization": f"Bearer {access_token}"})
        payload = self._json(response, safe_to_retry=True)
        error = payload.get("error") or {}
        if error and error.get("code") not in ("ok", 0, None):
            raise ProviderFailure("TikTok profile permission failed: " + str(error.get("message") or error.get("code")), safe_to_retry=True)
        return payload.get("data", {}).get("user", {})

    def creator_info(self, access_token: str) -> dict[str, Any]:
        response = self.client.post(f"{self.api_root}/post/publish/creator_info/query/",
                                    headers={"Authorization": f"Bearer {access_token}"}, json={})
        payload = self._json(response, safe_to_retry=True)
        error = payload.get("error") or {}
        if error and error.get("code") not in ("ok", 0, None):
            raise ProviderFailure("TikTok creator settings unavailable: " + str(error.get("message") or error.get("code")), safe_to_retry=True)
        return payload.get("data") or {}

    def publish(self, record, video_path: Path, account, access_token: str) -> dict[str, Any]:
        is_draft = record.mode == "draft"
        if is_draft and "video.upload" not in (account.scopes_json or []):
            raise ProviderFailure("This TikTok account is missing the video.upload permission.", safe_to_retry=True)
        if not is_draft and "video.publish" not in (account.scopes_json or []):
            raise ProviderFailure("This TikTok account is missing the video.publish permission.", safe_to_retry=True)
        if not is_draft:
            creator = self.creator_info(access_token)
            available = creator.get("privacy_level_options") or []
            requested = record.privacy_status
            if not requested or requested not in available:
                raise ProviderFailure("Choose a privacy level returned by TikTok creator settings before posting.", safe_to_retry=True)
            if not self.settings.tiktok_direct_post_audited and requested != "SELF_ONLY":
                raise ProviderFailure("TikTok limits Direct Post to private viewing until this app passes its audit.", safe_to_retry=True)
        file_size = video_path.stat().st_size
        chunk_size = min(file_size, 10 * 1024 * 1024)
        endpoint = (f"{self.api_root}/post/publish/inbox/video/init/" if is_draft
                    else f"{self.api_root}/post/publish/video/init/")
        source_info = {"source": "FILE_UPLOAD", "video_size": file_size,
                       "chunk_size": chunk_size,
                       "total_chunk_count": (file_size + chunk_size - 1) // chunk_size}
        post_info = {
            "title": record.description or record.title,
            "brand_content_toggle": False, "brand_organic_toggle": False,
            "is_aigc": False,
        }
        if not is_draft:
            options = record.interaction_settings_json or {}
            post_info.update({
                "privacy_level": record.privacy_status,
                "disable_comment": bool(options.get("disable_comment", False)),
                "disable_duet": bool(options.get("disable_duet", False)),
                "disable_stitch": bool(options.get("disable_stitch", False)),
            })
        response = self.client.post(endpoint, headers={"Authorization": f"Bearer {access_token}"},
                                    json={"post_info": post_info, "source_info": source_info})
        payload = self._json(response, safe_to_retry=True)
        error = payload.get("error") or {}
        if error and error.get("code") not in ("ok", 0, None):
            retry = error.get("code") in {"rate_limit_exceeded", "spam_risk_too_many_pending_share"}
            raise ProviderFailure("TikTok rejected the upload initialization: " + str(error.get("code")), safe_to_retry=retry)
        data = payload.get("data") or {}
        publish_id, upload_url = data.get("publish_id"), data.get("upload_url")
        if not publish_id or not upload_url:
            raise ProviderFailure("TikTok did not return an upload ID and upload URL.", safe_to_retry=False,
                                  reconciliation_required=True)
        with video_path.open("rb") as source:
            offset = 0
            while offset < file_size:
                chunk = source.read(chunk_size)
                last = offset + len(chunk) - 1
                upload = self.client.put(upload_url, content=chunk, headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{last}/{file_size}",
                })
                if upload.status_code not in (201, 206):
                    raise ProviderFailure("TikTok accepted the post request but the media transfer did not confirm; check post status before retrying.",
                                          reconciliation_required=True)
                offset += len(chunk)
        return {"status": "processing", "remote_publish_id": str(publish_id),
                "provider_result": {"mode": record.mode, "direct_post_audited": self.settings.tiktok_direct_post_audited}}

    def poll_publication(self, record, account, access_token: str) -> dict[str, Any]:
        if not record.remote_publish_id:
            raise ProviderFailure("TikTok post ID is missing; status cannot be confirmed.", reconciliation_required=True)
        response = self.client.post(f"{self.api_root}/post/publish/status/fetch/",
                                    headers={"Authorization": f"Bearer {access_token}"},
                                    json={"publish_id": record.remote_publish_id})
        payload = self._json(response, safe_to_retry=True)
        error = payload.get("error") or {}
        if error and error.get("code") not in ("ok", 0, None):
            raise ProviderFailure("TikTok status check failed: " + str(error.get("code")), safe_to_retry=True)
        data = payload.get("data") or {}
        status = data.get("status")
        ids = data.get("publicaly_available_post_id") or []
        if status == "PUBLISH_COMPLETE":
            if record.mode == "draft" and not ids:
                return {"status": "draft_uploaded", "remote_publish_id": record.remote_publish_id,
                        "provider_result": {"tiktok_status": status}}
            if not ids:
                return {"status": "processing", "remote_publish_id": record.remote_publish_id,
                        "provider_result": {"tiktok_status": status, "public_post_id_pending_moderation": True}}
            post_id = str(ids[0])
            username = str((account.profile_json or {}).get("username") or "")
            return {"status": "published", "post_id": post_id,
                    "url": f"https://www.tiktok.com/@{username}/video/{post_id}" if username else None,
                    "remote_publish_id": record.remote_publish_id,
                    "provider_result": {"tiktok_status": status}}
        if status == "SEND_TO_USER_INBOX":
            return {"status": "draft_uploaded", "remote_publish_id": record.remote_publish_id,
                    "provider_result": {"tiktok_status": status, "user_must_finish_in_tiktok": True}}
        if status == "FAILED":
            return {"status": "reconciliation_required", "remote_publish_id": record.remote_publish_id,
                    "error": str(data.get("fail_reason") or "TikTok reported a failed post.")}
        return {"status": "processing", "remote_publish_id": record.remote_publish_id,
                "provider_result": {"tiktok_status": status or "unknown"}}

    def collect_metrics(self, record, account, access_token: str) -> MetricsResult:
        if "video.list" not in (account.scopes_json or []):
            return MetricsResult("tiktok_video_query", {}, {key: "The account did not grant video.list." for key in
                                  ("views", "likes", "comments", "shares", "saves", "watch_time", "average_watch_duration", "audience_retention")})
        if not record.platform_post_id:
            return MetricsResult("tiktok_video_query", {}, {"views": "TikTok has not returned a public post ID yet."}, True)
        response = self.client.post(f"{self.api_root}/video/query/",
                                    params={"fields": "id,view_count,like_count,comment_count,share_count"},
                                    headers={"Authorization": f"Bearer {access_token}"},
                                    json={"filters": {"video_ids": [record.platform_post_id]}})
        payload = self._json(response, safe_to_retry=True)
        rows = (payload.get("data") or {}).get("videos") or []
        if not rows:
            return MetricsResult("tiktok_video_query", {}, {"views": "TikTok has not returned metrics for this post yet."}, True)
        row = rows[0]
        mapping = {"views": "view_count", "likes": "like_count", "comments": "comment_count", "shares": "share_count"}
        metrics = {name: int(row[key]) for name, key in mapping.items() if row.get(key) is not None}
        missing = {name: "TikTok's authorized video query does not expose this metric." for name in
                   ("views", "likes", "comments", "shares", "saves", "watch_time", "average_watch_duration", "audience_retention")
                   if name not in metrics}
        return MetricsResult("tiktok_video_query", metrics, missing)


class InstagramAdapter(PlatformAdapter):
    platform = "instagram"
    auth_url = "https://www.instagram.com/oauth/authorize"
    token_url = "https://api.instagram.com/oauth/access_token"
    required_scopes = {"instagram_business_basic"}
    publish_scopes = {"instagram_business_content_publishing"}
    metrics_scopes = {"instagram_business_manage_insights"}

    @property
    def api_root(self) -> str:
        return f"https://graph.instagram.com/{self.settings.instagram_api_version}"

    def authorization_url(self, state: str) -> str:
        query = urlencode({
            "client_id": self.settings.instagram_app_id,
            "redirect_uri": self.settings.instagram_oauth_redirect_uri,
            "response_type": "code",
            # Insights are intentionally not requested: Meta's Instagram Login
            # permission set does not promise a general Insights scope here.
            "scope": "instagram_business_basic,instagram_business_content_publishing",
            "state": state,
        })
        return f"{self.auth_url}?{query}"

    def exchange(self, code: str) -> OAuthTokens:
        response = self.client.post(self.token_url, data={
            "client_id": self.settings.instagram_app_id,
            "client_secret": self.settings.instagram_app_secret,
            "grant_type": "authorization_code", "redirect_uri": self.settings.instagram_oauth_redirect_uri,
            "code": code,
        })
        payload = self._json(response, safe_to_retry=True)
        access = str(payload.get("access_token") or "")
        if not access:
            raise ProviderFailure("Instagram did not return an access token.", safe_to_retry=True)
        token, expires = access, _int(payload.get("expires_in"))
        # Exchange short-lived OAuth token for a long-lived Instagram Login token when allowed.
        long_response = self.client.get(f"{self.api_root}/access_token", params={
            "grant_type": "ig_exchange_token", "client_secret": self.settings.instagram_app_secret,
            "access_token": access,
        })
        if 200 <= long_response.status_code < 300:
            long_data = long_response.json()
            if long_data.get("access_token"):
                token, expires = str(long_data["access_token"]), _int(long_data.get("expires_in"))
        profile = self.profile(token)
        account_id = str(profile.get("user_id") or profile.get("id") or payload.get("user_id") or "")
        scopes = _split_scopes(payload.get("permissions") or payload.get("scope"))
        return OAuthTokens(token, None, expires, None, scopes, account_id,
                           str(profile.get("username") or "Instagram professional account"), profile)

    def refresh(self, refresh_token: str) -> OAuthTokens:
        response = self.client.get(f"{self.api_root}/refresh_access_token", params={
            "grant_type": "ig_refresh_token", "access_token": refresh_token,
        })
        payload = self._json(response, safe_to_retry=True)
        access = str(payload.get("access_token") or "")
        if not access:
            raise ProviderFailure("Instagram token refresh did not return a token.", safe_to_retry=True)
        profile = self.profile(access)
        return OAuthTokens(access, None, _int(payload.get("expires_in")), None, [],
                           str(profile.get("user_id") or profile.get("id") or ""),
                           str(profile.get("username") or "Instagram account"), profile)

    def profile(self, access_token: str) -> dict[str, Any]:
        response = self.client.get(f"{self.api_root}/me", params={"fields": "user_id,username", "access_token": access_token})
        payload = self._json(response, safe_to_retry=True)
        return payload

    def publish(self, record, video_path: Path, account, access_token: str) -> dict[str, Any]:
        if not self.settings.instagram_content_publishing_enabled:
            raise ProviderFailure("Instagram content publishing is not enabled for this Meta app.", safe_to_retry=True)
        if "instagram_business_content_publishing" not in (account.scopes_json or []):
            raise ProviderFailure("This account is missing Instagram content-publishing permission.", safe_to_retry=True)
        hosted_url = _public_media_url(self.settings.s3_public_base_url, record.final_video_storage_key)
        if not hosted_url:
            raise ProviderFailure("Instagram needs a publicly reachable HTTPS video URL. Configure approved object storage or use manual publishing.", safe_to_retry=True)
        response = self.client.post(f"{self.api_root}/{account.platform_account_id}/media", params={
            "media_type": "REELS", "video_url": hosted_url,
            "caption": _caption(record), "share_to_feed": "true",
            "access_token": access_token,
        })
        payload = self._json(response, safe_to_retry=True)
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise ProviderFailure("Instagram did not return a media container ID.", safe_to_retry=False, reconciliation_required=True)
        # A created container is not a published post. Check its processing status before publishing it.
        status_response = self.client.get(f"{self.api_root}/{container_id}", params={
            "fields": "status_code", "access_token": access_token,
        })
        status = self._json(status_response, safe_to_retry=False, uncertain=True).get("status_code")
        if status != "FINISHED":
            return {"status": "processing", "remote_publish_id": container_id,
                    "provider_result": {"container_status": status or "unknown"}}
        return self._publish_container(container_id, account, access_token)

    def poll_publication(self, record, account, access_token: str) -> dict[str, Any]:
        if not record.remote_publish_id:
            raise ProviderFailure("Instagram media container ID is missing.", reconciliation_required=True)
        status_response = self.client.get(f"{self.api_root}/{record.remote_publish_id}", params={
            "fields": "status_code", "access_token": access_token,
        })
        status = self._json(status_response, safe_to_retry=True).get("status_code")
        if status == "FINISHED":
            return self._publish_container(record.remote_publish_id, account, access_token)
        if status == "ERROR":
            return {"status": "reconciliation_required", "error": "Instagram reported a media processing error."}
        if status == "EXPIRED":
            return {"status": "reconciliation_required", "error": "Instagram media container expired; verify account state before creating another."}
        return {"status": "processing", "remote_publish_id": record.remote_publish_id,
                "provider_result": {"container_status": status or "unknown"}}

    def _publish_container(self, container_id: str, account, access_token: str) -> dict[str, Any]:
        response = self.client.post(f"{self.api_root}/{account.platform_account_id}/media_publish",
                                    params={"creation_id": container_id, "access_token": access_token})
        payload = self._json(response, safe_to_retry=False, uncertain=True)
        post_id = str(payload.get("id") or "")
        if not post_id:
            raise ProviderFailure("Instagram accepted the publish request but did not return a post ID.",
                                  reconciliation_required=True)
        return {"status": "published", "post_id": post_id,
                "url": f"https://www.instagram.com/reel/{post_id}/",
                "provider_result": {"container_id": container_id}}

    def collect_metrics(self, record, account, access_token: str) -> MetricsResult:
        if not self.settings.instagram_insights_enabled or "instagram_business_manage_insights" not in (account.scopes_json or []):
            reason = "Instagram insights permission is unavailable for this account or app."
            return MetricsResult("instagram_media_insights", {}, {key: reason for key in
                                  ("views", "likes", "comments", "shares", "saves", "watch_time", "average_watch_duration", "audience_retention")})
        metrics: dict[str, int | float] = {}
        unavailable: dict[str, str] = {}
        mapping = {
            "views": "views", "likes": "likes", "comments": "comments", "shares": "shares",
            "saves": "saved", "average_watch_duration": "ig_reels_avg_watch_time",
            "watch_time": "ig_reels_video_view_total_time",
        }
        for output, metric in mapping.items():
            response = self.client.get(f"{self.api_root}/{record.platform_post_id}/insights", params={
                "metric": metric, "access_token": access_token,
            })
            try:
                payload = self._json(response, safe_to_retry=True)
            except ProviderFailure as exc:
                unavailable[output] = str(exc)
                continue
            rows = payload.get("data") or []
            if rows and rows[0].get("values"):
                value = rows[0]["values"][-1].get("value")
                if isinstance(value, (int, float)):
                    metrics[output] = value
                    continue
            unavailable[output] = "Meta did not return this metric for the selected Instagram media type/version."
        unavailable["audience_retention"] = "Meta did not return a retention curve through the requested media insights fields."
        delayed = not metrics
        return MetricsResult("instagram_media_insights", metrics, unavailable, delayed)


class YouTubeAdapter(PlatformAdapter):
    platform = "youtube"
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    data_root = "https://www.googleapis.com/youtube/v3"
    analytics_root = "https://youtubeanalytics.googleapis.com/v2"
    required_scopes = {"https://www.googleapis.com/auth/youtube.readonly"}
    publish_scopes = {"https://www.googleapis.com/auth/youtube.upload"}
    metrics_scopes = {"https://www.googleapis.com/auth/youtube.readonly"}

    analytics_scope = "https://www.googleapis.com/auth/yt-analytics.readonly"
    upload_scope = "https://www.googleapis.com/auth/youtube.upload"

    def authorization_url(self, state: str) -> str:
        scopes = ["openid", "email", "profile", self.upload_scope,
                  "https://www.googleapis.com/auth/youtube.readonly", self.analytics_scope]
        query = urlencode({
            "client_id": self.settings.youtube_client_id,
            "redirect_uri": self.settings.youtube_oauth_redirect_uri,
            "response_type": "code", "scope": " ".join(scopes),
            "state": state, "access_type": "offline", "include_granted_scopes": "true",
            "prompt": "consent",
        })
        return f"{self.auth_url}?{query}"

    def exchange(self, code: str) -> OAuthTokens:
        response = self.client.post(self.token_url, data={
            "client_id": self.settings.youtube_client_id,
            "client_secret": self.settings.youtube_client_secret,
            "code": code, "grant_type": "authorization_code",
            "redirect_uri": self.settings.youtube_oauth_redirect_uri,
        })
        payload = self._json(response, safe_to_retry=True)
        access = str(payload.get("access_token") or "")
        if not access:
            raise ProviderFailure("Google did not return a YouTube access token.", safe_to_retry=True)
        profile = self.profile(access)
        return OAuthTokens(access, payload.get("refresh_token"), _int(payload.get("expires_in")), None,
                           _split_scopes(payload.get("scope")), str(profile.get("id") or ""),
                           str((profile.get("snippet") or {}).get("title") or "YouTube channel"), profile)

    def refresh(self, refresh_token: str) -> OAuthTokens:
        response = self.client.post(self.token_url, data={
            "client_id": self.settings.youtube_client_id,
            "client_secret": self.settings.youtube_client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token",
        })
        payload = self._json(response, safe_to_retry=True)
        access = str(payload.get("access_token") or "")
        if not access:
            raise ProviderFailure("Google token refresh did not return an access token.", safe_to_retry=True)
        profile = self.profile(access)
        return OAuthTokens(access, refresh_token, _int(payload.get("expires_in")), None,
                           _split_scopes(payload.get("scope")), str(profile.get("id") or ""),
                           str((profile.get("snippet") or {}).get("title") or "YouTube channel"), profile)

    def profile(self, access_token: str) -> dict[str, Any]:
        response = self.client.get(f"{self.data_root}/channels", params={"part": "snippet", "mine": "true"},
                                   headers={"Authorization": f"Bearer {access_token}"})
        payload = self._json(response, safe_to_retry=True)
        items = payload.get("items") or []
        if not items:
            raise ProviderFailure("The authorized Google account has no YouTube channel available.", safe_to_retry=True)
        return items[0]

    def publish(self, record, video_path: Path, account, access_token: str) -> dict[str, Any]:
        scopes = set(account.scopes_json or [])
        if self.upload_scope not in scopes:
            raise ProviderFailure("This YouTube account is missing youtube.upload permission.", safe_to_retry=True)
        if record.mode == "draft":
            raise ProviderFailure("YouTube does not provide a separate upload-as-draft API; choose private, unlisted, public, or scheduled upload.", safe_to_retry=True)
        status = {"privacyStatus": record.privacy_status}
        if record.mode == "scheduled":
            scheduled = record.scheduled_at
            if not scheduled:
                raise ProviderFailure("YouTube scheduled upload needs a scheduled time.", safe_to_retry=True)
            status["privacyStatus"] = "private"
            status["publishAt"] = _as_utc(scheduled).isoformat().replace("+00:00", "Z")
        if status.get("privacyStatus") not in {"private", "unlisted", "public"}:
            raise ProviderFailure("Choose an explicit YouTube privacy setting before upload.", safe_to_retry=True)
        if record.mode == "scheduled" and status["privacyStatus"] != "private":
            raise ProviderFailure("YouTube scheduled publication requires a private upload with publishAt.", safe_to_retry=True)
        metadata = {
            "snippet": {"title": record.title[:100], "description": _caption(record), "categoryId": "22"},
            "status": status,
        }
        init = self.client.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json; charset=UTF-8",
                     "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(video_path.stat().st_size)},
            json=metadata,
        )
        if init.status_code < 200 or init.status_code >= 300:
            self._json(init, safe_to_retry=True)
        upload_url = init.headers.get("Location")
        if not upload_url:
            raise ProviderFailure("YouTube did not return a resumable upload URL; no media was sent.", safe_to_retry=True)
        try:
            with video_path.open("rb") as source:
                upload = self.client.put(upload_url, content=source,
                                         headers={"Content-Type": "video/mp4",
                                                  "Content-Length": str(video_path.stat().st_size)})
        except Exception as exc:
            raise ProviderFailure("YouTube upload outcome is uncertain. Check the account before retrying.",
                                  reconciliation_required=True) from exc
        payload = self._json(upload, safe_to_retry=False, uncertain=True)
        video_id = str(payload.get("id") or "")
        if not video_id:
            raise ProviderFailure("YouTube accepted the upload but returned no video ID.", reconciliation_required=True)
        if record.mode == "scheduled":
            return {"status": "scheduled_remote", "post_id": video_id,
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "provider_result": {"privacy_status": "private", "publish_at": status["publishAt"]}}
        if status["privacyStatus"] == "private":
            return {"status": "uploaded_private", "post_id": video_id,
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "provider_result": {"privacy_status": "private"}}
        return {"status": "published", "post_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "provider_result": {"privacy_status": status["privacyStatus"]}}

    def poll_publication(self, record, account, access_token: str) -> dict[str, Any]:
        if not record.platform_post_id:
            raise ProviderFailure("YouTube video ID is missing; scheduled status cannot be checked.", reconciliation_required=True)
        response = self.client.get(f"{self.data_root}/videos", params={"part": "status", "id": record.platform_post_id},
                                   headers={"Authorization": f"Bearer {access_token}"})
        payload = self._json(response, safe_to_retry=True)
        rows = payload.get("items") or []
        if not rows:
            return {"status": "processing", "provider_result": {"status": "not_returned_yet"}}
        privacy = (rows[0].get("status") or {}).get("privacyStatus")
        if privacy in {"public", "unlisted"}:
            return {"status": "published", "post_id": record.platform_post_id,
                    "url": f"https://www.youtube.com/watch?v={record.platform_post_id}",
                    "provider_result": {"privacy_status": privacy}}
        if privacy == "private" and record.mode == "scheduled":
            return {"status": "scheduled_remote", "post_id": record.platform_post_id,
                    "provider_result": {"privacy_status": privacy}}
        return {"status": "uploaded_private", "post_id": record.platform_post_id,
                "provider_result": {"privacy_status": privacy or "unknown"}}

    def collect_metrics(self, record, account, access_token: str) -> MetricsResult:
        response = self.client.get(f"{self.data_root}/videos", params={
            "part": "statistics", "id": record.platform_post_id,
        }, headers={"Authorization": f"Bearer {access_token}"})
        payload = self._json(response, safe_to_retry=True)
        rows = payload.get("items") or []
        if not rows:
            return MetricsResult("youtube_data_api", {}, {"views": "YouTube has not returned public statistics yet."}, True)
        stats = rows[0].get("statistics") or {}
        mapping = {"views": "viewCount", "likes": "likeCount", "comments": "commentCount"}
        metrics = {name: int(stats[key]) for name, key in mapping.items() if stats.get(key) is not None}
        unavailable = {name: "YouTube Data API public statistics do not expose this metric." for name in
                       ("shares", "saves", "watch_time", "average_watch_duration", "audience_retention")}
        if self.settings.youtube_analytics_enabled and self.analytics_scope in (account.scopes_json or []):
            today = datetime.now(timezone.utc).date().isoformat()
            start = (record.published_at.date() if record.published_at else datetime.now(timezone.utc).date()).isoformat()
            analytics = self.client.get(f"{self.analytics_root}/reports", params={
                "ids": "channel==MINE", "startDate": start, "endDate": today,
                "metrics": "estimatedMinutesWatched,averageViewDuration,averageViewPercentage,shares",
                "filters": f"video=={record.platform_post_id}",
            }, headers={"Authorization": f"Bearer {access_token}"})
            if 200 <= analytics.status_code < 300:
                report = analytics.json()
                headers = [entry.get("name") for entry in report.get("columnHeaders", [])]
                values = (report.get("rows") or [[]])[0]
                data = dict(zip(headers, values))
                if "estimatedMinutesWatched" in data:
                    metrics["watch_time"] = float(data["estimatedMinutesWatched"])
                    unavailable.pop("watch_time", None)
                if "averageViewDuration" in data:
                    metrics["average_watch_duration"] = float(data["averageViewDuration"])
                    unavailable.pop("average_watch_duration", None)
                if "averageViewPercentage" in data:
                    metrics["audience_retention"] = float(data["averageViewPercentage"])
                    unavailable.pop("audience_retention", None)
                if "shares" in data:
                    metrics["shares"] = int(data["shares"])
                    unavailable.pop("shares", None)
            else:
                unavailable["watch_time"] = "YouTube Analytics returned no authorized report yet."
                unavailable["average_watch_duration"] = unavailable["watch_time"]
                unavailable["audience_retention"] = unavailable["watch_time"]
                unavailable["shares"] = unavailable["watch_time"]
        else:
            unavailable["watch_time"] = "YouTube Analytics access is not enabled or was not granted."
            unavailable["average_watch_duration"] = unavailable["watch_time"]
            unavailable["audience_retention"] = unavailable["watch_time"]
        return MetricsResult("youtube_data_api+youtube_analytics_api", metrics, unavailable,
                             delayed=not metrics)


def adapter_for(platform: str, settings: Settings, client: httpx.Client | None = None) -> PlatformAdapter:
    adapters = {"tiktok": TikTokAdapter, "instagram": InstagramAdapter, "youtube": YouTubeAdapter}
    try:
        return adapters[platform](settings, client)
    except KeyError as exc:
        raise ValueError(f"Unsupported social platform: {platform}") from exc


def _public_media_url(base_url: str, storage_key: str) -> str | None:
    base = base_url.strip().rstrip("/")
    if not base.startswith("https://") or "localhost" in base or "127.0.0.1" in base:
        return None
    return base + "/" + storage_key.lstrip("/")


def _caption(record) -> str:
    hashtags = " ".join(str(tag).strip().lstrip("#") for tag in (record.hashtags_json or []) if str(tag).strip())
    body = record.description.strip()
    return (body + ("\n\n" if body and hashtags else "") +
            (" ".join("#" + tag for tag in hashtags.split()) if hashtags else ""))


def _safe_message(payload: dict[str, Any], status: int) -> str:
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("error_description") or error.get("code")
    else:
        message = payload.get("error_description") or payload.get("message") or error
    return f"Platform API returned HTTP {status}: {str(message or 'request failed')[:300]}"


def _split_scopes(value: Any) -> list[str]:
    if isinstance(value, list):
        return sorted({str(item).strip() for item in value if str(item).strip()})
    return sorted({item.strip() for item in str(value or "").replace(",", " ").split() if item.strip()})


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
