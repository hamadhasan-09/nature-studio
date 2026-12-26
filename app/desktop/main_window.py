"""Main PySide6 desktop window for AI Nature Content Production Studio."""
from __future__ import annotations

import json
import html
import os
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker, QTimer, QUrl, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication, QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QDateTimeEdit,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QProgressBar,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.config import get_settings, get_studio_config
from app.agents.final_video_editor import FinalVideoEditorAgent
from app.agents.sound_researcher import SoundResearchAgent
from app.db.models import (
    AmbientAudioAsset,
    ExportBundle,
    MotionPlanRecord,
    ProductionJob,
    QualityInspection,
    SourceAsset,
    StageRun,
    SoundResearchRun,
)
from app.db.session import get_session_factory
from app.desktop.theme import create_studio_icon
from app.desktop.bridge import DesktopTaskRunner
from app.desktop.read_model import DesktopSnapshot, read_desktop_snapshot, read_photo_recommendations
from app.orchestrator.engine import MasterOrchestrator
from app.platform.win_startup import (
    build_startup_command,
    disable_startup,
    enable_startup,
    is_startup_enabled,
    list_matching_entries,
    startup_command_valid,
)
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.domain import ApprovalDecisionType, JobStatus, WorkflowStage
from app.services.ambient_audio import scan_ambient_audio_folder
from app.services.flow_handoff import FLOW_URL, latest_handoff, queue_flow_clip, verify_handoff
from app.services.schedule_service import compute_schedule_status
from app.services.publishing import PublishingError, PublishingPerformanceAgent, PLATFORM_LABEL
from app.desktop.publishing_chart import PublishingChart
from app.storage import get_storage
from app.storage.local import LocalObjectStorage
from app.worker.service import BackgroundWorkerService, WorkerSnapshot


def _open_local_path(path_str: str) -> None:
    p = Path(path_str)
    target = p if p.is_dir() else p.parent
    if target.exists() and hasattr(os, "startfile"):
        os.startfile(str(target))  # type: ignore[attr-defined]


def _platform_code(value: str) -> str:
    normalized = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return {"instagram": "instagram_reels", "reels": "instagram_reels",
            "youtube": "youtube_shorts", "shorts": "youtube_shorts"}.get(normalized, normalized)


def _parse_datetime(value):
    if not value:
        return None
    from datetime import datetime
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.astimezone()


class NewJobDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, sources=()) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create Project")
        self.setMinimumWidth(460)
        cfg = get_studio_config()

        form = QFormLayout(self)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("e.g. Quiet Rain Over Pine Forest")
        form.addRow("Title:", self.title_edit)

        self.cat_combo = QComboBox()
        for c in cfg.categories:
            self.cat_combo.addItem(c.label, c.id)
        form.addRow("Category:", self.cat_combo)

        self.provider_combo = QComboBox()
        self.provider_combo.addItem("Google Flow (manual-assisted, default)", "google_flow")
        self.provider_combo.addItem("Manual drop-in folder", "manual")
        form.addRow("Video Provider:", self.provider_combo)

        self.dur_spin = QDoubleSpinBox()
        self.dur_spin.setRange(10.0, 15.0)
        self.dur_spin.setSingleStep(0.5)
        self.dur_spin.setValue(cfg.video_spec.default_duration_sec)
        form.addRow("Duration (sec):", self.dur_spin)

        self.dry_run_chk = QCheckBox("Dry-run test fixture (static MP4 — NOT real animated footage)")
        form.addRow("", self.dry_run_chk)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _on_accept(self) -> None:
        if len(self.title_edit.text().strip()) < 2:
            QMessageBox.warning(self, "Validation", "Please enter a job title (at least 2 characters).")
            return
        self.accept()

    def values(self) -> dict:
        return {
            "title": self.title_edit.text().strip(),
            "category": self.cat_combo.currentData(),
            "video_provider": self.provider_combo.currentData(),
            "target_duration_sec": float(self.dur_spin.value()),
            "dry_run": self.dry_run_chk.isChecked(),
        }


class NatureStudioWindow(QMainWindow):
    """Native desktop UI; closing hides to tray while BackgroundWorkerService keeps running."""

    def __init__(self, worker: BackgroundWorkerService, on_explicit_quit, *, defer_refresh: bool = False,
                 oauth_callback_ready: bool = True, oauth_callback_error: str | None = None) -> None:
        super().__init__()
        self.worker = worker
        self.tasks = DesktopTaskRunner(self)
        self._on_explicit_quit = on_explicit_quit
        self._allow_quit = False
        self._selected_job_id: str | None = None
        self._selected_source_id: str | None = None
        self._selected_project_id: str | None = None
        self._photo_recommendations: list[dict] = []
        self._sound_card_rows: list[dict] = []
        self._final_variant_rows: list[dict] = []
        self._final_edit_id: str | None = None
        self._publishing_agent = PublishingPerformanceAgent(get_settings(), get_storage())
        self._publishing_selected_record_id: str | None = None
        self._publish_preview_record_id: str | None = None
        self._oauth_callback_ready = oauth_callback_ready
        self._oauth_callback_error = oauth_callback_error
        self._sound_player = QMediaPlayer(self)
        self._sound_output = QAudioOutput(self)
        self._sound_player.setAudioOutput(self._sound_output)
        self._snapshot = DesktopSnapshot()
        self._refresh_inflight = False
        self._refresh_again = False
        self._tray_available = True
        self._desktop_ready = not defer_refresh

        self.setWindowTitle("Nature Studio — Desktop Production Studio")
        self.setWindowIcon(create_studio_icon())
        self.resize(1280, 820)

        self._build_ui()
        if self._desktop_ready:
            self.refresh_all()

        # Lightweight periodic refresh so UI mirrors background worker changes automatically
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(2500)
        self._refresh_timer.timeout.connect(self.refresh_light)
        self._refresh_timer.start()

    def _orch(self) -> MasterOrchestrator:
        return MasterOrchestrator(get_settings(), get_studio_config(), get_storage())

    def _submit(self, operation, on_success=None, *, control: bool = False) -> None:
        self.status_bar.showMessage('Working in the background…')
        def completed(result):
            self.status_bar.showMessage('Action completed.')
            if on_success:
                on_success(result)
            self.refresh_all()
        def failed(message):
            self.status_bar.showMessage('Action failed.')
            QMessageBox.warning(self, 'Action failed', message)
            self.refresh_all()
        self.tasks.submit(operation, completed, failed, control=control)

    def _resolve_storage_preview(self, key: str | None) -> Path | None:
        if not key:
            return None
        storage = get_storage()
        if isinstance(storage, LocalObjectStorage):
            p = storage.resolve_local_path(key)
            return p if p.exists() else None
        return None

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 10)
        root.setSpacing(12)

        # Header bar with global worker controls
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        t_lbl = QLabel("Nature Studio")
        t_lbl.setObjectName("title")
        self.sched_lbl = QLabel("Loading schedule…")
        self.sched_lbl.setObjectName("muted")
        title_col.addWidget(t_lbl)
        title_col.addWidget(self.sched_lbl)
        header.addLayout(title_col, 1)

        self.worker_badge = QLabel("Worker: stopped")
        self.worker_badge.setObjectName("badgeStop")
        header.addWidget(self.worker_badge)

        self.btn_pause_resume = QPushButton("Pause Worker")
        self.btn_pause_resume.clicked.connect(self._toggle_worker_pause)
        header.addWidget(self.btn_pause_resume)

        self.btn_stop_worker = QPushButton("Stop Worker")
        self.btn_stop_worker.setObjectName("danger")
        self.btn_stop_worker.clicked.connect(self._stop_worker)
        header.addWidget(self.btn_stop_worker)

        self.worker_menu_button = QToolButton()
        self.worker_menu_button.setText("Worker Menu")
        self.worker_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.worker_menu_button.setEnabled(False)
        header.addWidget(self.worker_menu_button)

        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self.refresh_all)
        header.addWidget(btn_refresh)

        self.btn_new_job = QPushButton("+ Create Project")
        self.btn_new_job.setObjectName("primary")
        self.btn_new_job.clicked.connect(self._open_new_job_dialog)
        header.addWidget(self.btn_new_job)
        btn_exit = QPushButton("Exit Studio")
        btn_exit.clicked.connect(self._on_explicit_quit)
        header.addWidget(btn_exit)
        root.addLayout(header)

        self.worker_progress = QProgressBar()
        self.worker_progress.setTextVisible(False)
        self.worker_progress.setRange(0, 1)
        self.worker_progress.setValue(0)
        self.worker_progress.setMaximumHeight(5)
        root.addWidget(self.worker_progress)

        # Main tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_overview_tab(), "Overview")
        self.tabs.addTab(self._build_sources_tab(), "PROJECTS")
        self.tabs.addTab(self._build_jobs_tab(), "Production Jobs")
        self.tabs.addTab(self._build_exports_tab(), "Exports")
        self.tabs.addTab(self._build_audio_tab(), "Ambient Audio")
        self.tabs.addTab(self._build_performance_tab(), "PERFORMANCE")
        self.tabs.addTab(self._build_settings_tab(), "Settings & Audit")
        root.addWidget(self.tabs, 1)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Export-only MVP · Google Flow manual-assisted · Close window minimizes to tray")

    def _build_stat_card(self, label: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        l = QLabel(label)
        l.setObjectName("muted")
        v = QLabel("0")
        v.setObjectName("statValue")
        lay.addWidget(l)
        lay.addWidget(v)
        return card, v

    def _build_overview_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        stats_row = QHBoxLayout()
        self.stat_labels: dict[str, QLabel] = {}
        for key, label in [
            ("sources", "Approved / Total Sources"),
            ("pending_sources", "Pending Source Review"),
            ("approvals", "Jobs Awaiting Approval"),
            ("dropins", "Awaiting Google Flow Clip"),
            ("exports", "Completed Exports"),
            ("failed", "Failed Jobs"),
        ]:
            card, val_lbl = self._build_stat_card(label)
            self.stat_labels[key] = val_lbl
            stats_row.addWidget(card)
        lay.addLayout(stats_row)

        info_box = QGroupBox("Workflow Pipeline (Human Gates Enforced · Export-Only)")
        info_lay = QHBoxLayout(info_box)
        info_lay.addWidget(QLabel(
            "1. Research  →  2. [Source Approval]  →  3. Motion Planning  →  "
            "4. Video Gen (Google Flow Manual)  →  5. Quality Inspection  →  "
            "6. [Human Approval]  →  7. Export"
        ))
        lay.addWidget(info_box)

        q_box = QGroupBox("Action Queue (Approvals & Google Flow Drop-Ins)")
        q_lay = QVBoxLayout(q_box)
        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["Gate / Action", "Job Title", "Category", "Job ID"])
        self.queue_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.doubleClicked.connect(self._open_selected_queue_job)
        q_lay.addWidget(self.queue_table)
        lay.addWidget(q_box, 1)
        return w

    def _build_performance_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        accounts_box = QGroupBox("Connected publishing accounts")
        accounts_lay = QVBoxLayout(accounts_box)
        self.performance_accounts = QTableWidget(0, 6)
        self.performance_accounts.setHorizontalHeaderLabels(["Platform", "Account", "Status", "Permissions", "Token expires", "Last error"])
        self.performance_accounts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.performance_accounts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        accounts_lay.addWidget(self.performance_accounts)
        self.performance_setup_hint = QLabel("Account publishing depends on each platform's approved app access and the permissions shown above. If unavailable, Nature Studio provides the official manual upload page.")
        self.performance_setup_hint.setWordWrap(True)
        self.performance_setup_hint.setObjectName("muted")
        accounts_lay.addWidget(self.performance_setup_hint)
        account_actions = QHBoxLayout()
        self.performance_platform_combo = QComboBox()
        for platform, label in (("tiktok", "TikTok"), ("instagram_reels", "Instagram Reels"), ("youtube_shorts", "YouTube Shorts")):
            self.performance_platform_combo.addItem(label, platform)
        account_actions.addWidget(self.performance_platform_combo)
        connect = QPushButton("Connect Account")
        connect.clicked.connect(self._connect_social_account)
        account_actions.addWidget(connect)
        disconnect = QPushButton("Disconnect Selected Account")
        disconnect.clicked.connect(self._disconnect_social_account)
        account_actions.addWidget(disconnect)
        account_actions.addStretch(1)
        accounts_lay.addLayout(account_actions)
        lay.addWidget(accounts_box)

        preview_box = QGroupBox("Approved Agent 4 video and publishing preview")
        form = QFormLayout(preview_box)
        self.publish_variant_combo = QComboBox()
        self.publish_variant_combo.currentIndexChanged.connect(self._on_publish_variant_changed)
        form.addRow("Approved video:", self.publish_variant_combo)
        self.publish_account_combo = QComboBox()
        form.addRow("Publishing account:", self.publish_account_combo)
        self.publish_rights_lbl = QLabel("Select a checksum-approved Agent 4 video.")
        self.publish_rights_lbl.setWordWrap(True)
        self.publish_rights_lbl.setObjectName("muted")
        form.addRow("Approval and rights:", self.publish_rights_lbl)
        self.publish_title_edit = QLineEdit()
        self.publish_title_edit.setMaxLength(100)
        form.addRow("Title:", self.publish_title_edit)
        self.publish_description_edit = QPlainTextEdit()
        self.publish_description_edit.setMaximumHeight(62)
        form.addRow("Description:", self.publish_description_edit)
        self.publish_mode_combo = QComboBox()
        self.publish_mode_combo.addItem("Publish now", "direct")
        self.publish_mode_combo.addItem("Schedule on this PC", "scheduled")
        self.publish_mode_combo.addItem("TikTok draft handoff", "draft")
        self.publish_when = QDateTimeEdit()
        self.publish_when.setCalendarPopup(True)
        self.publish_when.setDateTime(__import__("PySide6.QtCore", fromlist=["QDateTime"]).QDateTime.currentDateTime().addSecs(3600))
        self.publish_when.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.publish_privacy_combo = QComboBox()
        self.publish_privacy_combo.addItem("Private", "private")
        self.publish_privacy_combo.addItem("Unlisted", "unlisted")
        self.publish_privacy_combo.addItem("Public", "public")
        form.addRow("Action:", self.publish_mode_combo)
        form.addRow("Schedule time:", self.publish_when)
        form.addRow("YouTube privacy:", self.publish_privacy_combo)
        actions = QHBoxLayout()
        preview = QPushButton("Prepare Preview")
        preview.setObjectName("primary")
        preview.clicked.connect(self._prepare_publish_preview)
        actions.addWidget(preview)
        self.publish_confirm_button = QPushButton("Confirm and Publish")
        self.publish_confirm_button.setObjectName("primary")
        self.publish_confirm_button.clicked.connect(self._confirm_publish)
        actions.addWidget(self.publish_confirm_button)
        self.publish_open_handoff = QPushButton("Open Manual Upload")
        self.publish_open_handoff.clicked.connect(self._open_manual_upload)
        self.publish_open_handoff.setEnabled(False)
        actions.addWidget(self.publish_open_handoff)
        self.publish_retry_button = QPushButton("Retry Safe Failure")
        self.publish_retry_button.clicked.connect(self._retry_publishing)
        self.publish_retry_button.setEnabled(False)
        actions.addWidget(self.publish_retry_button)
        self.publish_reschedule_button = QPushButton("Confirm New Schedule")
        self.publish_reschedule_button.clicked.connect(self._reschedule_publishing)
        self.publish_reschedule_button.setEnabled(False)
        actions.addWidget(self.publish_reschedule_button)
        actions.addStretch(1)
        form.addRow(actions)
        lay.addWidget(preview_box)

        queue_box = QGroupBox("Queue, published videos and performance history")
        queue_lay = QVBoxLayout(queue_box)
        self.performance_queue = QTableWidget(0, 6)
        self.performance_queue.setHorizontalHeaderLabels(["Video", "Platform", "Status", "Scheduled / Published", "Account", "Details"])
        self.performance_queue.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.performance_queue.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.performance_queue.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.performance_queue.itemSelectionChanged.connect(self._on_publish_queue_selected)
        queue_lay.addWidget(self.performance_queue)
        self.performance_chart = PublishingChart()
        queue_lay.addWidget(self.performance_chart)
        self.performance_recommendation_lbl = QLabel("Recommendations use actual platform analytics only.")
        self.performance_recommendation_lbl.setWordWrap(True)
        queue_lay.addWidget(self.performance_recommendation_lbl)
        self.performance_observations = QTableWidget(0, 5)
        self.performance_observations.setHorizontalHeaderLabels(["Video / platform", "Window", "Actual metrics", "Unavailable", "Observed"])
        self.performance_observations.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.performance_observations.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        queue_lay.addWidget(self.performance_observations)
        lay.addWidget(queue_box, 1)
        return w

    def _connect_social_account(self) -> None:
        if not self._oauth_callback_ready:
            QMessageBox.warning(self, "Account connection unavailable", self._oauth_callback_error or
                                "Nature Studio's local OAuth callback is not running. Restart the app before connecting an account.")
            return
        platform = self.performance_platform_combo.currentData()
        def run():
            with get_session_factory()() as db:
                return self._publishing_agent.oauth_start(db, platform)
        def opened(url):
            QDesktopServices.openUrl(QUrl(url))
            self.status_bar.showMessage("Complete the official account authorization in your browser, then return here.")
        self._submit(run, opened, control=True)

    def _disconnect_social_account(self) -> None:
        row = self.performance_accounts.currentRow()
        item = self.performance_accounts.item(row, 0) if row >= 0 else None
        account_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not account_id:
            QMessageBox.information(self, "Disconnect account", "Select a connected account first.")
            return
        if QMessageBox.question(self, "Disconnect account", "Remove saved access for this account?") != QMessageBox.StandardButton.Yes:
            return
        self._submit(lambda: self._disconnect_account(account_id), control=True)

    def _disconnect_account(self, account_id):
        with get_session_factory()() as db:
            self._publishing_agent.disconnect(db, account_id)

    def _on_publish_variant_changed(self) -> None:
        variant = self.publish_variant_combo.currentData()
        if not variant:
            self.publish_rights_lbl.setText("Select a checksum-approved Agent 4 video.")
            return
        self.publish_rights_lbl.setText(
            f"{variant['platform']} · {variant['duration_sec']:.1f}s · {variant['width']}×{variant['height']} · "
            f"approved checksum {variant['checksum'][:16]}… · permitted: {', '.join(variant['legal_platforms'])}\n"
            f"Sound: {variant.get('sound_name', 'Unknown')} — {variant.get('sound_creator', 'Unknown creator')} · "
            f"license: {variant.get('sound_license', 'Unknown')} · rights basis: {variant.get('rights_basis', 'unknown')}"
        )
        self.publish_platform = variant["platform"]
        platform = variant["platform"]
        mode = self.publish_mode_combo.currentData()
        if platform == "tiktok":
            mode_index = self.publish_mode_combo.findData("draft")
            if mode_index < 0:
                self.publish_mode_combo.addItem("TikTok draft handoff", "draft")
            labels = [("Everyone", "PUBLIC_TO_EVERYONE"),
                      ("Friends / mutual followers", "MUTUAL_FOLLOW_FRIENDS"),
                      ("Only me", "SELF_ONLY")]
        else:
            draft_index = self.publish_mode_combo.findData("draft")
            if draft_index >= 0:
                self.publish_mode_combo.removeItem(draft_index)
            labels = (["Private", "private"], ["Unlisted", "unlisted"], ["Public", "public"])
        privacy = self.publish_privacy_combo.currentData()
        blocker = QSignalBlocker(self.publish_privacy_combo)
        self.publish_privacy_combo.clear()
        for label, value in labels:
            self.publish_privacy_combo.addItem(label, value)
        privacy_index = self.publish_privacy_combo.findData(privacy)
        if privacy_index >= 0:
            self.publish_privacy_combo.setCurrentIndex(privacy_index)
        del blocker

    def _prepare_publish_preview(self) -> None:
        variant = self.publish_variant_combo.currentData()
        if not variant:
            QMessageBox.information(self, "Publishing preview", "No checksum-approved Agent 4 video is available yet.")
            return
        mode = self.publish_mode_combo.currentData()
        scheduled = self.publish_when.dateTime().toPython().astimezone().isoformat() if mode == "scheduled" else None
        payload = {"variant_id": variant["id"], "platform": variant["platform"], "mode": mode,
                   "title": self.publish_title_edit.text().strip(),
                   "description": self.publish_description_edit.toPlainText().strip(),
                   "scheduled_at": scheduled, "scheduled_timezone": str(__import__("datetime").datetime.now().astimezone().tzinfo),
                   "privacy_status": self.publish_privacy_combo.currentData(),
                   "social_account_id": self.publish_account_combo.currentData()}
        def run():
            with get_session_factory()() as db:
                return self._publishing_agent.create_preview(
                    db, variant_id=payload["variant_id"], platform=payload["platform"], mode=payload["mode"],
                    title=payload["title"], description=payload["description"], scheduled_at=_parse_datetime(payload["scheduled_at"]),
                    scheduled_timezone=payload["scheduled_timezone"], privacy_status=payload["privacy_status"],
                    social_account_id=payload["social_account_id"])
        def done(record):
            self._publish_preview_record_id = record.id
            message = (f"Platform: {PLATFORM_LABEL.get(record.platform, record.platform)}\nTitle: {record.title}\n"
                       f"Mode: {record.mode}\nApproved video checksum: {record.final_video_sha256}\n\n"
                       "The platform will receive this exact approved video only after you confirm.")
            QMessageBox.information(self, "Publishing preview", message)
        self._submit(run, done, control=True)

    def _confirm_publish(self) -> None:
        if not self._publish_preview_record_id:
            QMessageBox.information(self, "Confirm publishing", "Prepare a preview first.")
            return
        with get_session_factory()() as db:
            from app.db.models import PublishingRecord
            record = db.get(PublishingRecord, self._publish_preview_record_id)
            summary = (f"Publish {record.title or 'this approved video'} to {PLATFORM_LABEL.get(record.platform, record.platform)}?\n\n"
                       f"Video checksum: {record.final_video_sha256}\nStatus after action may depend on platform confirmation.") if record else "Publishing preview was not found."
        if not record:
            return
        if QMessageBox.question(self, "Confirm publication", summary) != QMessageBox.StandardButton.Yes:
            return
        record_id = record.id
        def run():
            with get_session_factory()() as db:
                return self._publishing_agent.confirm(db, record_id, confirmed=True)
        self._submit(run, lambda row: self.status_bar.showMessage(f"Publishing status: {row.status}"), control=True)

    def _open_manual_upload(self) -> None:
        row = self.performance_queue.currentRow()
        item = self.performance_queue.item(row, 0) if row >= 0 else None
        url = item.data(Qt.ItemDataRole.UserRole) if item else None
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _build_sources_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        top = QHBoxLayout()
        res_box = QGroupBox("Photography Researcher")
        res_form = QFormLayout(res_box)
        self.research_cat = QComboBox()
        for c in get_studio_config().categories:
            self.research_cat.addItem(c.label, c.id)
        res_form.addRow("Category:", self.research_cat)
        self.chk_local = QCheckBox("My Recommended Photos")
        self.chk_local.setChecked(True)
        self.chk_pexels = QCheckBox("Pexels official API")
        self.chk_pexels.setChecked(True)
        self.chk_unsplash = QCheckBox("Unsplash official API")
        res_form.addRow(self.chk_local)
        res_form.addRow(self.chk_pexels)
        res_form.addRow(self.chk_unsplash)
        folder_row = QHBoxLayout()
        self.photo_folder_hint = QLabel(str(get_settings().resolve_path(get_settings().photos_inbox_dir)))
        self.photo_folder_hint.setWordWrap(True)
        self.photo_folder_hint.setObjectName("muted")
        open_photos = QPushButton("Open Folder")
        open_photos.clicked.connect(
            lambda: _open_local_path(str(get_settings().resolve_path(get_settings().photos_inbox_dir)))
        )
        folder_row.addWidget(self.photo_folder_hint, 1)
        folder_row.addWidget(open_photos)
        res_form.addRow("Local folder:", folder_row)
        research_actions = QHBoxLayout()
        self.btn_scan_local = QPushButton("Scan My Photos")
        self.btn_scan_local.setObjectName("primary")
        self.btn_scan_local.clicked.connect(self._scan_local_recommendations)
        self.btn_discover_online = QPushButton("Discover Online Photos")
        self.btn_discover_online.clicked.connect(self._discover_online_recommendations)
        research_actions.addWidget(self.btn_scan_local)
        research_actions.addWidget(self.btn_discover_online)
        res_form.addRow(research_actions)
        top.addWidget(res_box, 1)

        add_box = QGroupBox("Photo Library")
        add_form = QFormLayout(add_box)
        self.add_title = QLineEdit()
        self.add_cat = QComboBox()
        for c in get_studio_config().categories:
            self.add_cat.addItem(c.label, c.id)
        self.add_attest = QCheckBox("Confirm this is a genuine photograph")
        self.add_attest.setChecked(True)
        btn_pick = QPushButton("Import Photo…")
        btn_pick.clicked.connect(self._import_source_photo)
        add_form.addRow("Title:", self.add_title)
        add_form.addRow("Category:", self.add_cat)
        add_form.addRow(self.add_attest)
        add_form.addRow(btn_pick)
        top.addWidget(add_box, 1)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_lay = QVBoxLayout(left)
        target_row = QHBoxLayout()
        target_row.addWidget(QLabel("Add to project:"))
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        target_row.addWidget(self.project_combo, 1)
        self.btn_add_photos_to_project = QPushButton("Select Photo(s) for Project")
        self.btn_add_photos_to_project.setObjectName("primary")
        self.btn_add_photos_to_project.clicked.connect(self._select_recommendations_for_project)
        target_row.addWidget(self.btn_add_photos_to_project)
        left_lay.addLayout(target_row)

        self.sources_table = QTableWidget(0, 6)
        self.sources_table.setHorizontalHeaderLabels(["Preview", "Photo", "Score", "Source / Creator", "License", "Why it fits"])
        self.sources_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sources_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sources_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.sources_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources_table.itemSelectionChanged.connect(self._on_source_selected)
        left_lay.addWidget(self.sources_table, 3)

        left_lay.addWidget(QLabel("Selected Photos and Video Production"))
        self.project_photo_table = QTableWidget(0, 6)
        self.project_photo_table.setHorizontalHeaderLabels(
            ["Photo", "Project", "Motion Plan", "Google Flow", "Video Preview", "Quality Inspection"]
        )
        self.project_photo_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.project_photo_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.project_photo_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.project_photo_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.project_photo_table.itemSelectionChanged.connect(self._on_project_photo_selected)
        self.project_photo_table.setMinimumHeight(190)
        left_lay.addWidget(self.project_photo_table)

        project_actions = QHBoxLayout()
        self.btn_photo_prepare = QPushButton("Prepare Motion Prompt")
        self.btn_photo_prepare.setObjectName("primary")
        self.btn_photo_prepare.clicked.connect(self._prepare_photo_motion_prompt)
        self.btn_photo_copy_prompt = QPushButton("Copy Prompt")
        self.btn_photo_copy_prompt.clicked.connect(lambda: self._copy_flow_prompt())
        self.btn_photo_copy_negative = QPushButton("Copy Negative Prompt")
        self.btn_photo_copy_negative.clicked.connect(lambda: self._copy_flow_prompt(negative=True))
        self.btn_photo_open_flow = QPushButton("Open Google Flow")
        self.btn_photo_open_flow.clicked.connect(self._open_google_flow)
        self.btn_photo_import = QPushButton("Import Video…")
        self.btn_photo_import.setObjectName("primary")
        self.btn_photo_import.clicked.connect(self._import_flow_clip)
        for button in (self.btn_photo_prepare, self.btn_photo_copy_prompt, self.btn_photo_copy_negative,
                       self.btn_photo_open_flow, self.btn_photo_import):
            button.setEnabled(False)
            project_actions.addWidget(button)
        left_lay.addLayout(project_actions)
        self.project_flow_source_lbl = QLabel("Prepare a motion prompt to create a persistent Flow source copy.")
        self.project_flow_source_lbl.setWordWrap(True)
        self.project_flow_source_lbl.setOpenExternalLinks(True)
        self.project_flow_source_lbl.setObjectName("muted")
        left_lay.addWidget(self.project_flow_source_lbl)

        sounds_box = QGroupBox("Sound Recommendations for Selected Video")
        sounds_lay = QVBoxLayout(sounds_box)
        sounds_hdr = QHBoxLayout()
        self.btn_recommend_sounds = QPushButton("Recommend Sounds")
        self.btn_recommend_sounds.setObjectName("primary")
        self.btn_recommend_sounds.setEnabled(False)
        self.btn_recommend_sounds.clicked.connect(self._recommend_sounds)
        self.btn_manual_sound = QPushButton("Add Manually Found Sound")
        self.btn_manual_sound.setEnabled(False)
        self.btn_manual_sound.clicked.connect(self._add_manual_sound)
        self.sound_research_status_lbl = QLabel("Select a photo after its generated video passes inspection.")
        self.sound_research_status_lbl.setWordWrap(True)
        self.sound_research_status_lbl.setObjectName("muted")
        sounds_hdr.addWidget(self.btn_recommend_sounds)
        sounds_hdr.addWidget(self.btn_manual_sound)
        sounds_hdr.addWidget(self.sound_research_status_lbl, 1)
        sounds_lay.addLayout(sounds_hdr)
        cards_row = QHBoxLayout()
        self.sound_cards: list[dict[str, QWidget]] = []
        for card_index in range(3):
            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            card_lay = QVBoxLayout(card)
            title = QLabel(f"Sound {card_index + 1}")
            title.setObjectName("subtitle")
            body = QLabel("No recommendation yet.")
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            source = QLabel("")
            source.setOpenExternalLinks(True)
            source.setWordWrap(True)
            buttons = QHBoxLayout()
            preview = QPushButton("Preview")
            preview.setEnabled(False)
            preview.clicked.connect(lambda _checked=False, idx=card_index: self._preview_sound(idx))
            select = QPushButton("Select for Agent 4")
            select.setEnabled(False)
            select.clicked.connect(lambda _checked=False, idx=card_index: self._select_sound(idx))
            buttons.addWidget(preview)
            buttons.addWidget(select)
            card_lay.addWidget(title)
            card_lay.addWidget(body, 1)
            card_lay.addWidget(source)
            card_lay.addLayout(buttons)
            self.sound_cards.append({"frame": card, "title": title, "body": body, "source": source,
                                     "preview": preview, "select": select})
            cards_row.addWidget(card, 1)
        sounds_lay.addLayout(cards_row)
        left_lay.addWidget(sounds_box)

        final_box = QGroupBox("Final Video Review")
        final_lay = QVBoxLayout(final_box)
        self.final_edit_status_lbl = QLabel("Select a video with three sound recommendations to prepare its final edit.")
        self.final_edit_status_lbl.setWordWrap(True)
        self.final_edit_status_lbl.setObjectName("muted")
        final_lay.addWidget(self.final_edit_status_lbl)
        self.final_video_table = QTableWidget(0, 5)
        self.final_video_table.setHorizontalHeaderLabels(["Platform", "Preview", "Selected Sound", "Quality Inspection", "Decision"])
        self.final_video_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.final_video_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.final_video_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.final_video_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.final_video_table.itemSelectionChanged.connect(self._render_final_variant_details)
        self.final_video_table.cellDoubleClicked.connect(self._open_final_variant)
        final_lay.addWidget(self.final_video_table)
        self.final_video_detail_lbl = QLabel("Final sound, rights, duration, and checksum details appear here.")
        self.final_video_detail_lbl.setWordWrap(True)
        self.final_video_detail_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        final_lay.addWidget(self.final_video_detail_lbl)
        final_buttons = QHBoxLayout()
        self.btn_final_approve = QPushButton("Approve Final Video")
        self.btn_final_approve.setObjectName("primary")
        self.btn_final_approve.clicked.connect(lambda: self._decide_final_video("approved"))
        self.btn_final_reject = QPushButton("Reject Final Video")
        self.btn_final_reject.setObjectName("danger")
        self.btn_final_reject.clicked.connect(lambda: self._decide_final_video("rejected"))
        self.btn_final_change_sound = QPushButton("Change Sound")
        self.btn_final_change_sound.clicked.connect(self._change_final_sound)
        self.btn_final_regenerate = QPushButton("Regenerate Final Edit")
        self.btn_final_regenerate.clicked.connect(self._regenerate_final_edit)
        for button in (self.btn_final_approve, self.btn_final_reject,
                       self.btn_final_change_sound, self.btn_final_regenerate):
            button.setEnabled(False)
            final_buttons.addWidget(button)
        final_lay.addLayout(final_buttons)
        left_lay.addWidget(final_box)
        split.addWidget(left)

        preview_box = QGroupBox("Photo Preview & Source Details")
        p_lay = QVBoxLayout(preview_box)
        self.source_preview_lbl = QLabel("Select one or more recommended photos")
        self.source_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source_preview_lbl.setMinimumSize(220, 320)
        self.source_meta_lbl = QLabel("")
        self.source_meta_lbl.setWordWrap(True)
        self.source_meta_lbl.setObjectName("muted")
        p_lay.addWidget(self.source_preview_lbl, 1)
        p_lay.addWidget(self.source_meta_lbl)
        split.addWidget(preview_box)
        split.setSizes([870, 310])
        lay.addWidget(split, 1)
        return w

    def _build_jobs_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        split = QSplitter(Qt.Orientation.Vertical)
        top_w = QWidget()
        top_lay = QVBoxLayout(top_w)
        self.jobs_table = QTableWidget(0, 7)
        self.jobs_table.setHorizontalHeaderLabels(["Title", "Category", "Stage", "Status", "Provider", "QA", "ID"])
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.jobs_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.jobs_table.itemSelectionChanged.connect(self._on_job_selected)
        top_lay.addWidget(self.jobs_table)
        split.addWidget(top_w)

        detail_box = QGroupBox("Selected Job Details & Controls")
        d_lay = QVBoxLayout(detail_box)
        self.job_detail_header = QLabel("Select a job to inspect its MotionPlan, Google Flow handoff, QA report, and gates.")
        self.job_detail_header.setWordWrap(True)
        d_lay.addWidget(self.job_detail_header)

        ctrl_row = QHBoxLayout()
        self.btn_job_approve_src = QPushButton("Approve Source")
        self.btn_job_approve_src.setObjectName("primary")
        self.btn_job_approve_src.clicked.connect(lambda: self._job_gate("source", ApprovalDecisionType.APPROVED))

        self.btn_job_copy_prompt = QPushButton("Copy Flow Prompt")
        self.btn_job_copy_prompt.clicked.connect(lambda: self._copy_flow_prompt())

        self.btn_job_import_clip = QPushButton("Import Google Flow Clip…")
        self.btn_job_import_clip.setObjectName("primary")
        self.btn_job_import_clip.clicked.connect(self._import_flow_clip)

        self.btn_job_approve_final = QPushButton("Approve & Export")
        self.btn_job_approve_final.setObjectName("primary")
        self.btn_job_approve_final.clicked.connect(lambda: self._job_gate("human", ApprovalDecisionType.APPROVED))

        self.btn_job_pause = QPushButton("Pause")
        self.btn_job_pause.setObjectName("warn")
        self.btn_job_pause.clicked.connect(lambda: self._job_control("pause"))

        self.btn_job_resume = QPushButton("Resume")
        self.btn_job_resume.clicked.connect(lambda: self._job_control("resume"))

        self.btn_job_stop = QPushButton("Stop")
        self.btn_job_stop.setObjectName("danger")
        self.btn_job_stop.clicked.connect(lambda: self._job_control("stop"))

        self.btn_job_retry = QPushButton("Retry")
        self.btn_job_retry.clicked.connect(lambda: self._job_control("retry"))

        self.btn_job_open_video = QPushButton("Open Video")
        self.btn_job_open_video.clicked.connect(self._open_job_video)

        for btn in (
            self.btn_job_approve_src,
            self.btn_job_copy_prompt,
            self.btn_job_import_clip,
            self.btn_job_approve_final,
            self.btn_job_pause,
            self.btn_job_resume,
            self.btn_job_stop,
            self.btn_job_retry,
            self.btn_job_open_video,
        ):
            ctrl_row.addWidget(btn)
        ctrl_row.addStretch()
        d_lay.addLayout(ctrl_row)

        flow_row = QHBoxLayout()
        self.btn_flow_source = QPushButton("Open Source Image")
        self.btn_flow_source.clicked.connect(self._open_flow_source)
        self.btn_flow_open = QPushButton("Open Google Flow")
        self.btn_flow_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(FLOW_URL)))
        self.btn_flow_negative = QPushButton("Copy Negative Prompt")
        self.btn_flow_negative.clicked.connect(lambda: self._copy_flow_prompt(negative=True))
        for button in (self.btn_flow_source, self.btn_flow_open, self.btn_flow_negative):
            flow_row.addWidget(button)
        flow_row.addStretch()
        d_lay.addLayout(flow_row)

        detail_split = QHBoxLayout()
        self.job_preview_lbl = QLabel("No media preview")
        self.job_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.job_preview_lbl.setFixedSize(210, 300)
        detail_split.addWidget(self.job_preview_lbl)

        self.job_info_tabs = QTabWidget()
        self.qa_table = QTableWidget(0, 4)
        self.qa_table.setHorizontalHeaderLabels(["Check", "Passed", "Measured", "Threshold"])
        self.qa_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.qa_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.job_info_tabs.addTab(self.qa_table, "Quality Inspection")

        self.prompt_text_view = QPlainTextEdit()
        self.prompt_text_view.setReadOnly(True)
        self.job_info_tabs.addTab(self.prompt_text_view, "Motion Plan / Flow Prompt")

        self.stage_runs_table = QTableWidget(0, 5)
        self.stage_runs_table.setHorizontalHeaderLabels(["Stage", "Agent", "Attempt", "Status", "Duration (ms)"])
        self.stage_runs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.stage_runs_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.job_info_tabs.addTab(self.stage_runs_table, "Stage History")

        detail_split.addWidget(self.job_info_tabs, 1)
        d_lay.addLayout(detail_split, 1)
        split.addWidget(detail_box)
        split.setSizes([280, 380])
        lay.addWidget(split, 1)
        return w

    def _build_exports_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        hdr = QHBoxLayout()
        hdr.addWidget(QLabel("Exported Bundles (Manual Publishing Only — Instagram Reels, YouTube Shorts, TikTok)"))
        btn_open_exp = QPushButton("Open Exports Folder")
        btn_open_exp.clicked.connect(lambda: _open_local_path(str(get_settings().resolve_path(get_settings().exports_dir))))
        hdr.addWidget(btn_open_exp)
        lay.addLayout(hdr)

        self.exports_table = QTableWidget(0, 6)
        self.exports_table.setHorizontalHeaderLabels(["Title", "Version", "Platforms", "Fixture?", "Export Directory", "Integrity"])
        self.exports_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.exports_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.exports_table.doubleClicked.connect(self._open_selected_export_dir)
        lay.addWidget(self.exports_table, 1)
        return w

    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        hdr = QHBoxLayout()
        self.audio_hint_lbl = QLabel("")
        self.audio_hint_lbl.setObjectName("muted")
        btn_scan = QPushButton("Scan Audio Folder")
        btn_scan.setObjectName("primary")
        btn_scan.clicked.connect(self._scan_audio)
        btn_open = QPushButton("Open Audio Folder")
        btn_open.clicked.connect(lambda: _open_local_path(str(get_settings().resolve_path(get_settings().ambient_audio_dir))))
        hdr.addWidget(self.audio_hint_lbl, 1)
        hdr.addWidget(btn_open)
        hdr.addWidget(btn_scan)
        lay.addLayout(hdr)

        self.audio_table = QTableWidget(0, 6)
        self.audio_table.setHorizontalHeaderLabels(["Title", "Category / Atmosphere", "Length · Format", "Level / Quality", "Noise Estimate", "License"])
        self.audio_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.audio_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audio_table.doubleClicked.connect(self._preview_audio_table_row)
        lay.addWidget(self.audio_table, 1)
        return w

    def _build_settings_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        startup_box = QGroupBox("Windows Startup & Tray Behavior")
        s_lay = QVBoxLayout(startup_box)
        self.chk_win_startup = QCheckBox("Start Nature Studio automatically with Windows (minimized to system tray)")
        self.chk_win_startup.setChecked(is_startup_enabled())
        self.chk_win_startup.toggled.connect(self._toggle_win_startup)
        self.startup_cmd_lbl = QLabel(f"Command: {build_startup_command(minimized=True)}")
        self.startup_cmd_lbl.setObjectName("muted")
        self.startup_cmd_lbl.setWordWrap(True)
        self.startup_entries_lbl = QLabel("")
        self.startup_entries_lbl.setObjectName("muted")
        s_lay.addWidget(self.chk_win_startup)
        s_lay.addWidget(self.startup_cmd_lbl)
        s_lay.addWidget(self.startup_entries_lbl)
        repair = QPushButton("Repair Startup Registration")
        repair.clicked.connect(lambda: self._toggle_win_startup(True))
        s_lay.addWidget(repair)
        lay.addWidget(startup_box)

        cfg_box = QGroupBox("Backend Configuration (Local Defaults · Optional Cloud)")
        self.cfg_status_lbl = QLabel("")
        self.cfg_status_lbl.setWordWrap(True)
        c_lay = QVBoxLayout(cfg_box)
        c_lay.addWidget(self.cfg_status_lbl)
        lay.addWidget(cfg_box)

        audit_box = QGroupBox("Audit Trail")
        a_lay = QVBoxLayout(audit_box)
        self.audit_table = QTableWidget(0, 4)
        self.audit_table.setHorizontalHeaderLabels(["Time", "Actor", "Event", "Message"])
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        a_lay.addWidget(self.audit_table)
        lay.addWidget(audit_box, 1)
        return w

    # ---------------- Window lifecycle (close-to-tray) ----------------
    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_quit:
            event.accept()
            return
        event.ignore()
        if self._tray_available:
            self.hide()
            self.status_bar.showMessage("Minimized to system tray — background worker continues running.")
        else:
            self.showMinimized()
            self.status_bar.showMessage("System tray unavailable. Studio is minimized to the taskbar.")

    def set_tray_available(self, available: bool) -> None:
        self._tray_available = available
        if not available and not self.isVisible():
            self.showNormal()
            self.status_bar.showMessage("System tray unavailable. Studio remains open.")

    def set_worker_menu(self, menu) -> None:
        self.worker_menu_button.setMenu(menu)
        self.worker_menu_button.setEnabled(self._desktop_ready)

    def prepare_for_quit(self) -> None:
        self._allow_quit = True
        self._refresh_timer.stop()
        self.tasks.begin_shutdown()

    # ---------------- Worker snapshot updates ----------------
    @Slot(object)
    def apply_worker_snapshot(self, snap: WorkerSnapshot) -> None:
        if snap.state == "running":
            self.worker_badge.setObjectName("badgeOk")
            self.btn_pause_resume.setText("Pause Worker")
            self.btn_stop_worker.setEnabled(True)
        elif snap.state == "paused":
            self.worker_badge.setObjectName("badgeWarn")
            self.btn_pause_resume.setText("Resume Worker")
            self.btn_stop_worker.setEnabled(True)
        else:
            self.worker_badge.setObjectName("badgeStop")
            self.btn_pause_resume.setText("Start Worker")
            self.btn_stop_worker.setEnabled(False)
        self.worker_badge.setStyle(self.worker_badge.style())
        txt = f"Worker: {snap.state}"
        if snap.active_job_title:
            txt += f" · {snap.active_job_title[:20]}"
        elif snap.pending_count:
            txt += f" · {snap.pending_count} pending"
        self.worker_badge.setText(txt)
        self.worker_progress.setRange(0, 0 if snap.active_job_id else 1)
        if not snap.active_job_id:
            self.worker_progress.setValue(0)
        if snap.last_error:
            self.status_bar.showMessage(f"Worker error: {snap.last_error}")

    def _toggle_worker_pause(self) -> None:
        snap = self.worker.get_snapshot()
        if snap.state == "running":
            self.worker.pause()
        elif snap.state == "paused":
            self.worker.resume()
        else:
            self.worker.start()

    def _stop_worker(self) -> None:
        self.worker.request_stop()
        self.status_bar.showMessage('Background worker is stopping.')

    # ---------------- Data refresh ----------------
    def refresh_light(self) -> None:
        self.apply_worker_snapshot(self.worker.get_snapshot())
        if self._desktop_ready and self.isVisible() and not self.isMinimized():
            self._request_refresh()

    def refresh_all(self) -> None:
        self.apply_worker_snapshot(self.worker.get_snapshot())
        if self._desktop_ready:
            self._request_refresh()

    def mark_desktop_ready(self) -> None:
        self._desktop_ready = True
        self.tabs.setEnabled(True)
        self.btn_new_job.setEnabled(True)
        self.btn_pause_resume.setEnabled(True)
        self.worker_menu_button.setEnabled(self.worker_menu_button.menu() is not None)
        self.status_bar.showMessage('Studio ready.')
        self.refresh_all()

    def show_initializing(self) -> None:
        self.tabs.setEnabled(False)
        self.btn_new_job.setEnabled(False)
        self.btn_pause_resume.setEnabled(False)
        self.btn_stop_worker.setEnabled(False)
        self.status_bar.showMessage('Starting Studio in the background...')

    def _request_refresh(self) -> None:
        if self._refresh_inflight:
            self._refresh_again = True
            return
        self._refresh_inflight = True
        job_id, source_id, project_id = self._selected_job_id, self._selected_source_id, self._selected_project_id
        def finish(snapshot):
            self._refresh_inflight = False
            if (job_id, source_id, project_id) == (
                self._selected_job_id, self._selected_source_id, self._selected_project_id
            ):
                self._snapshot = snapshot
                self._render_snapshot()
            else:
                self._refresh_again = True
            if self._refresh_again:
                self._refresh_again = False
                self._request_refresh()
        def failed(message):
            self._refresh_inflight = False
            self.status_bar.showMessage(f'Desktop refresh failed: {message}')
            if self._refresh_again:
                self._refresh_again = False
                self._request_refresh()
        self.tasks.submit(lambda: read_desktop_snapshot(job_id, source_id, project_id), finish, failed)

    @staticmethod
    def _fill_table(table, rows, selected_id=None):
        blocker = QSignalBlocker(table)
        table.setRowCount(len(rows))
        for index, (values, item_id) in enumerate(rows):
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0 and item_id is not None:
                    item.setData(Qt.ItemDataRole.UserRole, item_id)
                table.setItem(index, column, item)
            if item_id is not None and item_id == selected_id:
                table.selectRow(index)
        del blocker

    def _render_snapshot(self) -> None:
        snap = self._snapshot
        sched = snap.schedule
        self.sched_lbl.setText(f"Daily slot: {sched['daily_post_time']} ({sched['timezone']})  |  State: {sched['state']}")
        counts = {
            'sources': f"{sum(a.approval_status == 'approved' for a in snap.sources)} / {len(snap.sources)}",
            'pending_sources': sum(a.approval_status == 'pending' for a in snap.sources),
            'approvals': sum(j.status == JobStatus.AWAITING_APPROVAL.value for j in snap.jobs),
            'dropins': sum(j.status == JobStatus.AWAITING_DROPIN.value for j in snap.jobs),
            'exports': len(snap.exports),
            'failed': sum(j.status == JobStatus.FAILED.value for j in snap.jobs),
        }
        for key, value in counts.items():
            self.stat_labels[key].setText(str(value))
        queue = [j for j in snap.jobs if j.status in (JobStatus.AWAITING_APPROVAL.value, JobStatus.AWAITING_DROPIN.value)]
        selected_queue = self.queue_table.selectedItems()
        queue_id = selected_queue[0].data(Qt.ItemDataRole.UserRole) if selected_queue else None
        self._fill_table(self.queue_table, [((('Google Flow Drop-In' if j.status == JobStatus.AWAITING_DROPIN.value else j.current_stage.replace('_', ' ').title()), j.title, j.category, j.id), j.id) for j in queue], queue_id)
        project_id = self._selected_project_id
        if not project_id and self._selected_job_id:
            selected_job = next((item for item in snap.jobs if item.id == self._selected_job_id), None)
            project_id = selected_job.project_id if selected_job else None
        blocker = QSignalBlocker(self.project_combo)
        self.project_combo.clear()
        for project in snap.projects:
            if project.status == "active":
                self.project_combo.addItem(f"{project.title} · {project.category}", project.id)
        project_index = self.project_combo.findData(project_id) if project_id else -1
        if project_index >= 0:
            self.project_combo.setCurrentIndex(project_index)
        self._selected_project_id = self.project_combo.currentData()
        del blocker
        self._render_photo_recommendations()
        self._render_project_photo_table(snap)
        job_rows = []
        for j in snap.jobs:
            qa = snap.qa.get(j.id)
            score = f"{'PASS' if qa.passed else 'FAIL'} ({qa.overall_score})" if qa else '-'
            job_rows.append(((j.title + (' [dry-run]' if j.dry_run else ''), j.category, j.current_stage, j.status, j.video_provider, score, j.id[:8]), j.id))
        self._fill_table(self.jobs_table, job_rows, self._selected_job_id)
        self._fill_table(self.exports_table, [((str((b.manifest_json or {}).get('title') or b.job_id), f'v{b.version}', ', '.join(b.platforms or []), 'YES (do not post)' if ((b.manifest_json or {}).get('video') or {}).get('is_synthetic_test_fixture') else 'No', b.local_export_dir, b.integrity_status or 'legacy unverified'), None) for b in snap.exports])
        def audio_row(asset):
            analysis = asset.audio_analysis_json or {}
            signal = analysis.get("signal") or {}
            atmosphere = analysis.get("atmosphere") or "Unknown"
            levels = (f"RMS {signal.get('estimated_rms_dbfs')} dBFS · peak {signal.get('peak_dbfs')} dBFS · "
                      f"quality {signal.get('quality_score')}/100" if signal.get("available") else "Unavailable")
            noise = (f"{signal.get('noise_floor_dbfs')} dBFS · SNR est. {signal.get('estimated_snr_db')} dB"
                     if signal.get("available") else "Unavailable")
            categories = ", ".join(asset.category_tags or []) + f" · {atmosphere}"
            return ((asset.title, categories, f"{asset.duration_sec:.1f}s · {asset.sample_rate} Hz · {asset.channels} ch · {asset.file_format}",
                     levels, noise, asset.license_name), asset.id)
        self._fill_table(self.audio_table, [audio_row(asset) for asset in snap.audio])
        self.audio_hint_lbl.setText(f"Ambient audio folder: {get_settings().resolve_path(get_settings().ambient_audio_dir)}")
        self._fill_table(self.audit_table, [((e.created_at.isoformat()[:19], e.actor, e.event_type, e.message), None) for e in snap.audit])
        self._load_settings_status()
        self._render_source_preview()
        if snap.job_id == self._selected_job_id:
            self._render_job_detail(self._selected_job_id)
        self._render_publishing_panel(snap)

    def _render_publishing_panel(self, snap: DesktopSnapshot) -> None:
        self.performance_accounts.setRowCount(len(snap.publishing_accounts))
        for row, account in enumerate(snap.publishing_accounts):
            platform_name = PLATFORM_LABEL.get(account["platform"], account["platform"])
            item = QTableWidgetItem(platform_name)
            item.setData(Qt.ItemDataRole.UserRole, account["id"])
            self.performance_accounts.setItem(row, 0, item)
            self.performance_accounts.setItem(row, 1, QTableWidgetItem(account["account_name"]))
            self.performance_accounts.setItem(row, 2, QTableWidgetItem(account["status"]))
            scope_text = ", ".join(account["scopes"]) or "No granted scopes reported"
            self.performance_accounts.setItem(row, 3, QTableWidgetItem(f"{account['permission_status']} · {scope_text}"))
            expires = account["token_expires_at"].isoformat()[:19] if account["token_expires_at"] else "Not supplied"
            self.performance_accounts.setItem(row, 4, QTableWidgetItem(expires))
            self.performance_accounts.setItem(row, 5, QTableWidgetItem(account.get("last_error") or ""))

        selected_variant = self.publish_variant_combo.currentData()
        selected_variant_id = selected_variant.get("id") if isinstance(selected_variant, dict) else None
        blocker = QSignalBlocker(self.publish_variant_combo)
        self.publish_variant_combo.clear()
        for video in snap.publishing_variants:
            label = (f"{video['project_name']} · {PLATFORM_LABEL.get(video['platform'], video['platform'])} · "
                     f"{video['duration_sec']:.1f}s · {video['checksum'][:10]}")
            self.publish_variant_combo.addItem(label, video)
        selected_index = next((i for i in range(self.publish_variant_combo.count())
                               if self.publish_variant_combo.itemData(i).get("id") == selected_variant_id), -1)
        if selected_index >= 0:
            self.publish_variant_combo.setCurrentIndex(selected_index)
        del blocker
        self._on_publish_variant_changed()
        selected_account_id = self.publish_account_combo.currentData()
        blocker = QSignalBlocker(self.publish_account_combo)
        self.publish_account_combo.clear()
        platform = self.publish_variant_combo.currentData()
        expected = {"instagram_reels": "instagram", "youtube_shorts": "youtube", "tiktok": "tiktok"}.get(
            platform.get("platform") if platform else "")
        self.publish_account_combo.addItem("Manual handoff if official API is unavailable", None)
        for account in snap.publishing_accounts:
            if account["platform"] == expected and account["status"] == "connected":
                self.publish_account_combo.addItem(f"{account['account_name']} · {account['permission_status']}", account["id"])
        account_index = self.publish_account_combo.findData(selected_account_id)
        if account_index >= 0:
            self.publish_account_combo.setCurrentIndex(account_index)
        del blocker

        rows = snap.publishing_queue
        self.performance_queue.setRowCount(len(rows))
        for row_index, post in enumerate(rows):
            title = post["title"] or "Approved nature video"
            first = QTableWidgetItem(title)
            first.setData(Qt.ItemDataRole.UserRole, post.get("handoff_url"))
            self.performance_queue.setItem(row_index, 0, first)
            self.performance_queue.setItem(row_index, 1, QTableWidgetItem(PLATFORM_LABEL.get(post["platform"], post["platform"])))
            self.performance_queue.setItem(row_index, 2, QTableWidgetItem(post["status"]))
            when = post.get("published_at") or post.get("scheduled_at") or post.get("created_at")
            self.performance_queue.setItem(row_index, 3, QTableWidgetItem(when.isoformat()[:19] if when else ""))
            self.performance_queue.setItem(row_index, 4, QTableWidgetItem(post.get("account_name") or "Manual handoff"))
            details = post.get("last_error") or post.get("post_url") or post["mode"]
            self.performance_queue.setItem(row_index, 5, QTableWidgetItem(str(details)[:160]))
            self.performance_queue.item(row_index, 0).setData(Qt.ItemDataRole.UserRole + 1, post["id"])
        self._on_publish_queue_selected()

        performance = snap.publishing_performance or {}
        observations = performance.get("observations") or []
        self.performance_observations.setRowCount(len(observations))
        chart_values = []
        for index, observation in enumerate(observations):
            self.performance_observations.setItem(index, 0, QTableWidgetItem(
                f"{observation.get('title') or 'Nature video'} · {PLATFORM_LABEL.get(observation['platform'], observation['platform'])}"))
            self.performance_observations.setItem(index, 1, QTableWidgetItem(observation["window"]))
            metrics = observation.get("metrics") or {}
            unavailable = observation.get("unavailable") or {}
            self.performance_observations.setItem(index, 2, QTableWidgetItem(
                ", ".join(f"{key}: {value}" for key, value in metrics.items()) or "No metrics returned"))
            self.performance_observations.setItem(index, 3, QTableWidgetItem(
                ", ".join(f"{key}: {value}" for key, value in unavailable.items()) or ""))
            observed = observation.get("observed_at")
            self.performance_observations.setItem(index, 4, QTableWidgetItem(observed.isoformat()[:19] if observed else ""))
            if observation["window"] == "7d" and metrics.get("views") is not None:
                chart_values.append((f"{observation.get('platform')} {str(observation.get('platform_post_id') or '')[:4]}", float(metrics["views"])))
        self.performance_chart.set_values(chart_values)
        recommendations = performance.get("recommendations") or []
        self.performance_recommendation_lbl.setText("\n".join(recommendations) if recommendations else "No actual platform metrics have been collected yet.")

    def _on_publish_queue_selected(self) -> None:
        row = self.performance_queue.currentRow()
        post_id = None
        url = None
        status = None
        if row >= 0 and self.performance_queue.item(row, 0):
            post_id = self.performance_queue.item(row, 0).data(Qt.ItemDataRole.UserRole + 1)
            url = self.performance_queue.item(row, 0).data(Qt.ItemDataRole.UserRole)
            status = self.performance_queue.item(row, 2).text()
        self.publish_open_handoff.setEnabled(bool(url))
        self.publish_retry_button.setEnabled(status == "failed_safe_retry")
        self.publish_reschedule_button.setEnabled(status == "needs_reconfirmation")
        self._publishing_selected_record_id = post_id

    def _retry_publishing(self) -> None:
        if not self._publishing_selected_record_id:
            return
        if QMessageBox.question(self, "Retry confirmed safe failure", "The platform reported that retrying is safe. Try this same approved video again?") != QMessageBox.StandardButton.Yes:
            return
        record_id = self._publishing_selected_record_id
        def run():
            with get_session_factory()() as db:
                return self._publishing_agent.retry(db, record_id, confirmed=True)
        self._submit(run, lambda row: self.status_bar.showMessage(f"Publishing status: {row.status}"), control=True)

    def _reschedule_publishing(self) -> None:
        record_id = self._publishing_selected_record_id
        if not record_id:
            return
        schedule = self.publish_when.dateTime().toPython().astimezone()
        if QMessageBox.question(self, "Confirm new schedule",
                                f"The previous time passed while Studio was closed. Confirm a new publication time?\n\n{schedule.isoformat()}") != QMessageBox.StandardButton.Yes:
            return
        timezone_name = str(__import__("datetime").datetime.now().astimezone().tzinfo)
        def run():
            with get_session_factory()() as db:
                return self._publishing_agent.reschedule(db, record_id, scheduled_at=schedule,
                                                          scheduled_timezone=timezone_name, confirmed=True)
        self._submit(run, lambda row: self.status_bar.showMessage(f"Schedule saved for {row.scheduled_at.isoformat()}"), control=True)

    def _on_source_selected(self) -> None:
        self._render_source_preview()
        self.btn_add_photos_to_project.setEnabled(
            bool(self.project_combo.currentData() and self.sources_table.selectionModel().selectedRows())
        )

    def _render_source_preview(self) -> None:
        selected_rows = self.sources_table.selectionModel().selectedRows()
        if selected_rows:
            row = selected_rows[0].row()
            item = self.sources_table.item(row, 1)
            recommendation_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            recommendation = next((r for r in self._photo_recommendations if r["id"] == recommendation_id), None)
            if recommendation:
                image = recommendation.get("thumbnail")
                if image is not None and not image.isNull():
                    self.source_preview_lbl.setPixmap(QPixmap.fromImage(image).scaled(
                        240, 360, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    ))
                else:
                    self.source_preview_lbl.setText("Preview unavailable")
                analysis = recommendation.get("analysis") or {}
                scores = analysis.get("scores") or {}
                self.source_meta_lbl.setText(
                    f"{recommendation['origin']} · {recommendation['photographer']}\n"
                    f"{recommendation['license_name']} · {recommendation['width']}×{recommendation['height']}\n"
                    f"Quality {scores.get('image_quality', 0):.0f} · Composition {scores.get('composition', 0):.0f} · "
                    f"Lighting {scores.get('lighting', 0):.0f} · Realism {scores.get('realism', 0):.0f}\n"
                    f"{recommendation['explanation']}\nSource: {recommendation.get('source_url') or 'Local photo folder'}"
                    f"\nCreator: {recommendation.get('creator_url') or 'User Library'}"
                    f"\nLicense details: {recommendation.get('license_url') or recommendation['license_name']}"
                    f"\nAttribution: {recommendation.get('attribution_text') or 'No attribution listed'}"
                )
                self._selected_source_id = recommendation.get("source_asset_id")
                return
        image = self._snapshot.source_preview
        if image is not None and not image.isNull():
            self.source_preview_lbl.setPixmap(QPixmap.fromImage(image))
        else:
            self.source_preview_lbl.setText("Select one or more recommended photos")
        self.source_meta_lbl.setText("")

    def _render_photo_recommendations(self) -> None:
        table = self.sources_table
        blocker = QSignalBlocker(table)
        table.setRowCount(len(self._photo_recommendations))
        for row, rec in enumerate(self._photo_recommendations):
            table.setRowHeight(row, 76)
            preview_item = QTableWidgetItem()
            if rec["thumbnail"] is not None and not rec["thumbnail"].isNull():
                preview_item.setIcon(QIcon(QPixmap.fromImage(rec["thumbnail"])))
            table.setItem(row, 0, preview_item)
            title_item = QTableWidgetItem(rec["title"])
            title_item.setData(Qt.ItemDataRole.UserRole, rec["id"])
            table.setItem(row, 1, title_item)
            table.setItem(row, 2, QTableWidgetItem(f"{rec['score']:.1f}"))
            table.setItem(row, 3, QTableWidgetItem(f"{rec['origin']} · {rec['photographer']}"))
            table.setItem(row, 4, QTableWidgetItem(rec["license_name"]))
            table.setItem(row, 5, QTableWidgetItem(rec["explanation"]))
        del blocker
        self.btn_add_photos_to_project.setEnabled(
            bool(self.project_combo.currentData() and table.selectionModel().selectedRows())
        )

    def _render_project_photo_table(self, snap: DesktopSnapshot) -> None:
        rows = snap.project_photos
        table = self.project_photo_table
        blocker = QSignalBlocker(table)
        table.setRowCount(len(rows))
        project = next((item for item in snap.projects if item.id == self._selected_project_id), None)
        for index, selection in enumerate(rows):
            table.setRowHeight(index, 72)
            asset = selection.source_asset
            title_item = QTableWidgetItem(asset.title)
            job = snap.project_photo_jobs.get(asset.id)
            title_item.setData(Qt.ItemDataRole.UserRole, job.id if job else None)
            title_item.setData(Qt.ItemDataRole.UserRole + 1, asset.id)
            preview = snap.project_photo_previews.get(asset.id)
            if preview is not None and not preview.isNull():
                title_item.setIcon(QIcon(QPixmap.fromImage(preview)))
            table.setItem(index, 0, title_item)
            table.setItem(index, 1, QTableWidgetItem(project.title if project else ""))
            plan = snap.project_photo_plans.get(asset.id)
            table.setItem(index, 2, QTableWidgetItem("Prompt ready" if plan else "Not prepared"))

            flow_meta = snap.project_photo_handoffs.get(asset.id) or {}
            handoff = flow_meta.get("handoff") or {}
            flow_import = flow_meta.get("flow_import") or {}
            if job and job.final_video_storage_key:
                flow_status = "Imported"
            elif job and job.status == JobStatus.AWAITING_DROPIN.value:
                flow_status = "Waiting for download"
            elif flow_import:
                flow_status = "Import queued"
            elif job and job.status == JobStatus.AWAITING_SOUND.value:
                flow_status = "Video ready"
            elif job and job.status == JobStatus.FAILED.value:
                flow_status = "Failed"
            elif job and job.status in (JobStatus.PENDING.value, JobStatus.RUNNING.value):
                flow_status = "Processing"
            elif job and job.video_provider != "google_flow":
                flow_status = "Manual provider"
            else:
                flow_status = "Not prepared"
            table.setItem(index, 3, QTableWidgetItem(flow_status))

            video_item = QTableWidgetItem("" if asset.id in snap.project_video_previews else "—")
            video_preview = snap.project_video_previews.get(asset.id)
            if video_preview is not None and not video_preview.isNull():
                video_item.setIcon(QIcon(QPixmap.fromImage(video_preview)))
                video_item.setToolTip("Imported video preview")
            table.setItem(index, 4, video_item)

            qa = snap.qa.get(job.id) if job else None
            quality = (f"{'PASS' if qa.passed else 'FAIL'} · {qa.overall_score:.0f}/100"
                       if qa else "Waiting")
            table.setItem(index, 5, QTableWidgetItem(quality))
            if job and job.id == self._selected_job_id:
                table.selectRow(index)
        del blocker
        self._update_project_photo_actions()

    def _on_project_photo_selected(self) -> None:
        rows = self.project_photo_table.selectionModel().selectedRows()
        if not rows:
            self._update_project_photo_actions()
            return
        item = self.project_photo_table.item(rows[0].row(), 0)
        if not item:
            return
        job_id = item.data(Qt.ItemDataRole.UserRole)
        asset_id = item.data(Qt.ItemDataRole.UserRole + 1)
        self._selected_source_id = asset_id
        if job_id and job_id != self._selected_job_id:
            self._selected_job_id = job_id
            self._request_refresh()
        else:
            self._update_project_photo_actions()

    def _update_project_photo_actions(self) -> None:
        job = next((item for item in self._snapshot.jobs if item.id == self._selected_job_id), None)
        asset_id = self._selected_source_id
        plan = self._snapshot.plan if self._snapshot.job_id == self._selected_job_id else None
        metadata = self._snapshot.handoff or {}
        handoff = metadata.get("handoff") or {}
        if (not job or not job.project_id or job.project_id != self._selected_project_id
                or job.source_asset_id != asset_id):
            self.btn_recommend_sounds.setEnabled(False)
            self.btn_manual_sound.setEnabled(False)
            self._render_final_edit(None)
            for button in (self.btn_photo_prepare, self.btn_photo_copy_prompt, self.btn_photo_copy_negative,
                           self.btn_photo_open_flow, self.btn_photo_import):
                button.setEnabled(False)
            self.project_flow_source_lbl.setText("Select a project photo to see its production handoff.")
            self._render_sound_recommendations(None)
            return
        self.btn_photo_prepare.setEnabled(
            job.video_provider == "google_flow" and job.status == JobStatus.READY_FOR_PRODUCTION.value
        )
        self.btn_photo_copy_prompt.setEnabled(bool(plan))
        self.btn_photo_copy_negative.setEnabled(bool(plan))
        self.btn_photo_open_flow.setEnabled(bool(handoff))
        self.btn_photo_import.setEnabled(
            job.video_provider == "google_flow" and job.status == JobStatus.AWAITING_DROPIN.value
        )
        video = self._snapshot.project_photo_videos.get(asset_id)
        qa = self._snapshot.qa.get(job.id)
        sound_ready = bool(video and video.status == "completed" and video.normalized_storage_key
                           and qa and qa.video_generation_id == video.id and qa.passed)
        self.btn_recommend_sounds.setEnabled(sound_ready)
        self.btn_manual_sound.setEnabled(sound_ready)
        sound_run = self._snapshot.project_photo_sound_runs.get(asset_id)
        self._render_sound_recommendations(sound_run)
        self._render_final_edit(self._snapshot.project_photo_final_edits.get(asset_id))
        if handoff.get("source_path"):
            source_path = Path(handoff["source_path"])
            source_link = QUrl.fromLocalFile(str(source_path)).toString()
            expected = handoff.get("expected_path", "")
            self.project_flow_source_lbl.setText(
                f'<a href="{source_link}">Open persistent Flow source image</a>'
                f" · {source_path}<br>Expected download: {expected}"
            )
        elif job.video_provider == "google_flow":
            self.project_flow_source_lbl.setText(
                "Prepare the motion prompt to save this photo and its handoff details for Google Flow."
            )
        else:
            self.project_flow_source_lbl.setText("This photo uses the manual video provider.")

    def _render_final_edit(self, edit: dict | None) -> None:
        self._final_edit_id = edit.get("id") if edit else None
        self._final_variant_rows = list(edit.get("variants") or []) if edit else []
        table = self.final_video_table
        previous_id = self._selected_final_variant_id()
        blocker = QSignalBlocker(table)
        table.setRowCount(len(self._final_variant_rows))
        platform_names = {"instagram_reels": "Instagram Reels", "youtube_shorts": "YouTube Shorts", "tiktok": "TikTok"}
        for index, variant in enumerate(self._final_variant_rows):
            platform = QTableWidgetItem(platform_names.get(variant["platform"], variant["platform"]))
            platform.setData(Qt.ItemDataRole.UserRole, variant["id"])
            table.setItem(index, 0, platform)
            preview = QTableWidgetItem("" if variant["id"] in self._snapshot.project_final_previews else "—")
            image = self._snapshot.project_final_previews.get(variant["id"])
            if image is not None and not image.isNull():
                preview.setIcon(QIcon(QPixmap.fromImage(image)))
            preview.setToolTip("Double-click to open the finished video.")
            table.setItem(index, 1, preview)
            table.setItem(index, 2, QTableWidgetItem(
                f"{variant['sound_name']} — {variant['sound_creator']}"
            ))
            video_passed = bool((variant.get("video_quality_report") or {}).get("passed"))
            audio_passed = bool((variant.get("audio_quality_report") or {}).get("passed"))
            table.setItem(index, 3, QTableWidgetItem(
                f"Visual {'PASS' if video_passed else 'FAIL'} · Audio {'PASS' if audio_passed else 'FAIL'}"
            ))
            approval = variant.get("approval")
            decision = approval.get("decision", "") if approval else "Pending review"
            table.setItem(index, 4, QTableWidgetItem(decision.replace("_", " ").title()))
            if previous_id and previous_id == variant["id"]:
                table.selectRow(index)
        del blocker
        if not edit:
            self.final_edit_status_lbl.setText("No final edit has been created for this generated video.")
        else:
            self.final_edit_status_lbl.setText(f"{edit.get('status', 'unknown').replace('_', ' ').title()} · {edit.get('summary', '')}")
        run = self._snapshot.project_photo_sound_runs.get(self._selected_source_id)
        editable_statuses = {"awaiting_licensed_audio", "render_failed", "quality_failed", "awaiting_final_approval"}
        can_edit = not edit or edit.get("status") in editable_statuses
        can_change_sound = bool(run and len(run.recommendations) == 3 and can_edit)
        self.btn_final_change_sound.setEnabled(can_change_sound)
        self.btn_final_regenerate.setEnabled(bool(edit and can_edit))
        self._render_final_variant_details()

    def _selected_final_variant_id(self) -> str | None:
        if not hasattr(self, "final_video_table"):
            return None
        rows = self.final_video_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.final_video_table.item(rows[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _selected_final_variant(self) -> dict | None:
        variant_id = self._selected_final_variant_id()
        return next((item for item in self._final_variant_rows if item["id"] == variant_id), None)

    def _render_final_variant_details(self) -> None:
        variant = self._selected_final_variant()
        if not variant:
            self.final_video_detail_lbl.setText("Select a final variant to review its sound, rights, quality report, and checksum.")
            self.btn_final_approve.setEnabled(False)
            self.btn_final_reject.setEnabled(False)
            return
        video_report = variant.get("video_quality_report") or {}
        audio_report = variant.get("audio_quality_report") or {}
        approval = variant.get("approval")
        checks = []
        checks.extend(video_report.get("checks") or [])
        checks.extend(video_report.get("technical_checks") or [])
        checks.extend(audio_report.get("checks") or [])
        failures = [str(item.get("name", "quality check")) for item in checks if not item.get("passed", False)]
        rights = ", ".join(variant.get("legal_platforms") or []) or "None recorded"
        attribution = variant.get("attribution_text") or ("Required; see license" if variant.get("attribution_required") else "Not listed by source")
        approval_text = (f"Decision: {approval['decision']} · checksum: {approval['checksum']}"
                         if approval else "No final decision has been recorded.")
        self.final_video_detail_lbl.setText(
            f"Sound: {variant['sound_name']} — {variant['sound_creator']}\n"
            f"Reason: {variant.get('selection_reason') or 'Not available'}\n"
            f"License: {variant.get('license_name') or 'Unknown'} · permitted platforms: {rights}\n"
            f"Attribution: {attribution}\n"
            f"Usage limits: {variant.get('usage_restrictions') or 'Not listed'}\n"
            f"Rights basis: {variant.get('rights_basis') or 'Unknown'}"
            f"{(' · ' + variant['rights_attestation']) if variant.get('rights_attestation') else ''}\n"
            f"Visual QA: {'PASS' if video_report.get('passed') else 'FAIL'} · "
            f"Audio QA: {'PASS' if audio_report.get('passed') else 'FAIL'}"
            f"{(' · Failed checks: ' + ', '.join(failures)) if failures else ''}\n"
            f"Duration: {variant.get('duration_sec', 0):.2f}s · "
            f"Resolution: {variant.get('width')}×{variant.get('height')} · {variant.get('fps')} FPS\n"
            f"Final video SHA-256: {variant.get('final_video_sha256')}\n{approval_text}"
        )
        can_decide = (variant.get("status") == "ready_for_approval" and not approval
                      and bool(video_report.get("passed")) and bool(audio_report.get("passed")))
        self.btn_final_approve.setEnabled(can_decide)
        self.btn_final_reject.setEnabled(can_decide)

    def _open_final_variant(self, row: int, _column: int) -> None:
        if row < 0 or row >= len(self._final_variant_rows):
            return
        path = self._resolve_storage_preview(self._final_variant_rows[row].get("final_video_storage_key"))
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _decide_final_video(self, decision: str) -> None:
        variant = self._selected_final_variant()
        if not variant:
            return
        variant_id = variant["id"]
        def decide() -> str:
            with get_session_factory()() as db:
                FinalVideoEditorAgent(get_settings(), get_studio_config(), get_storage()).approve_variant(
                    db, variant_id, decision, reviewer="human"
                )
                return decision
        label = "approved" if decision == "approved" else "rejected"
        self._submit(decide, lambda _result: self.status_bar.showMessage(f"Final video {label}; decision is bound to its checksum."))

    def _change_final_sound(self) -> None:
        run = self._snapshot.project_photo_sound_runs.get(self._selected_source_id)
        if not run or len(run.recommendations) != 3:
            return
        recommendations = list(sorted(run.recommendations, key=lambda item: item.rank))
        available = [item for item in recommendations if item.local_audio_asset_id]
        if not available:
            QMessageBox.information(
                self, "Sound file needed",
                "These recommendations do not include a local audio file. Add a sound you are allowed to use to the configured local sound folder and refresh the sound shortlist. Preview links will not be downloaded.",
            )
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Change Final Video Sound")
        dialog.setMinimumWidth(500)
        form = QFormLayout(dialog)
        platform = QComboBox()
        configured = get_studio_config().schedule.target_platforms
        platform_names = {"instagram_reels": "Instagram Reels", "youtube_shorts": "YouTube Shorts", "tiktok": "TikTok"}
        platform_ids = list(dict.fromkeys(_platform_code(value) for value in configured))
        for value in platform_ids:
            platform.addItem(platform_names.get(value, value), value)
        selected_variant = self._selected_final_variant()
        if selected_variant:
            idx = platform.findData(selected_variant["platform"])
            if idx >= 0:
                platform.setCurrentIndex(idx)
        sound = QComboBox()
        for rec in available:
            sound.addItem(f"{rec.sound_name} — {rec.creator}", rec.id)
        existing = selected_variant.get("sound_recommendation_id") if selected_variant else run.selected_recommendation_id
        sound_idx = sound.findData(existing)
        if sound_idx >= 0:
            sound.setCurrentIndex(sound_idx)
        attest = QCheckBox("I verified that I own this sound or have a license for this platform")
        form.addRow("Platform version:", platform)
        form.addRow("Sound:", sound)
        form.addRow(attest)
        note = QLabel("The sound file must already be in your local library. A platform-specific license cannot be used for another platform.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target_platform = platform.currentData()
        selected = next((item for item in available if item.id == sound.currentData()), None)
        if not target_platform or not selected:
            return
        declared = {_platform_code(value) for value in selected.legal_platforms or []}
        if target_platform not in declared and declared:
            QMessageBox.warning(self, "Platform not covered", "The selected sound's recorded license excludes this platform. Choose a sound with permission for the platform.")
            return
        if target_platform not in declared and not attest.isChecked():
            QMessageBox.warning(self, "Rights confirmation needed", "No permission is recorded for this platform. Confirm that you verified the sound rights before rendering.")
            return
        edit_input = {"sound_overrides": {target_platform: selected.id},
                      "rights_attested_platforms": [target_platform] if target_platform not in declared else [],
                      "sound_research_run_id": run.id}
        job_id = self._selected_job_id
        def edit() -> str:
            with get_session_factory()() as db:
                record = FinalVideoEditorAgent(get_settings(), get_studio_config(), get_storage()).edit_job(
                    db, job_id, **edit_input
                )
                return record.id
        self._submit(edit, lambda _edit_id: self.status_bar.showMessage("A new platform-specific final edit was created."))

    def _regenerate_final_edit(self) -> None:
        edit_id = self._final_edit_id
        if not edit_id:
            return
        def regenerate() -> str:
            with get_session_factory()() as db:
                edit = FinalVideoEditorAgent(get_settings(), get_studio_config(), get_storage()).regenerate(db, edit_id)
                return edit.id
        self._submit(regenerate, lambda _new_id: self.status_bar.showMessage("Final video edit regenerated and inspected."))

    def _render_sound_recommendations(self, run: SoundResearchRun | None) -> None:
        self._sound_card_rows = sorted(list(run.recommendations), key=lambda item: item.rank) if run else []
        discovery = (run.discovery_context_json or {}).get("discovery_sources", []) if run else []
        if not run:
            self.sound_research_status_lbl.setText("No sound shortlist for this video yet. Recommendations are stored per generated video.")
        else:
            platform_notes = []
            for item in discovery:
                if item.get("status") in {"manual_fallback", "missing_credentials", "permission_required", "unavailable"}:
                    url = item.get("manual_discovery_url") or item.get("source_url")
                    platform_notes.append(f"{item.get('platform')}: {item.get('message')}" + (f" <a href=\"{html.escape(url)}\">Open official source</a>" if url else ""))
            suffix = (" · " + "<br>".join(platform_notes)) if platform_notes else ""
            self.sound_research_status_lbl.setText(
                f"{len(self._sound_card_rows)} recommendation(s) · {run.status.replace('_', ' ')}" + suffix
            )
        for index, card in enumerate(self.sound_cards):
            recommendation = self._sound_card_rows[index] if index < len(self._sound_card_rows) else None
            card["frame"].setVisible(recommendation is not None)
            if not recommendation:
                card["title"].setText(f"Sound {index + 1}")
                card["body"].setText("No recommendation available.")
                card["source"].setText("")
                card["preview"].setEnabled(False)
                card["select"].setEnabled(False)
                continue
            card["title"].setText(f"#{recommendation.rank} · {recommendation.sound_name} — {recommendation.creator}")
            history = recommendation.ranking_history_json or []
            rank_history = ("Rank history: " + ", ".join(
                f"{item.get('date')}: {item.get('rank') if item.get('rank') is not None else 'unranked'}"
                for item in history[-5:]
            )) if history else "Rank history: unavailable"
            stats_date = recommendation.statistics_date or "Unavailable"
            popularity = recommendation.popularity_text or "Popularity statistics unavailable"
            legal = ", ".join(recommendation.legal_platforms or []) or "None confirmed"
            attribution = (recommendation.attribution_text or "Required; see license") if recommendation.attribution_required else "Not listed by source"
            info = [
                f"Platform: {recommendation.platform}",
                f"Popularity: {popularity}",
                f"Trending rank: {recommendation.trending_rank if recommendation.trending_rank is not None else 'Unavailable'} · Statistics date: {stats_date}",
                rank_history,
                f"Length: {f'{recommendation.duration_sec:g} seconds' if recommendation.duration_sec is not None else 'Unavailable'}",
                f"License: {recommendation.license_name}",
                f"Attribution: {attribution}",
                f"Platforms listed as permitted: {legal}",
                f"Use limits: {recommendation.usage_restrictions or 'Not specified by source'}",
                f"Why it fits: {recommendation.suitability_explanation}",
            ]
            card["body"].setText("\n".join(info))
            source_url = recommendation.original_source_url
            if source_url and source_url.startswith(("https://", "http://")):
                card["source"].setText(f'<a href="{html.escape(source_url)}">Original source / license details</a>')
            elif source_url:
                card["source"].setText(f"Local source: {html.escape(Path(source_url).name)}")
            else:
                card["source"].setText("Original source link unavailable")
            card["preview"].setEnabled(bool(recommendation.preview_url))
            is_selected = recommendation.id == run.selected_recommendation_id
            existing_edit = self._snapshot.project_photo_final_edits.get(self._selected_source_id) or {}
            can_resume = bool(is_selected and not existing_edit)
            card["select"].setText(
                "Prepare Final Edit" if can_resume else "Selected for Agent 4" if is_selected else "Select for Agent 4"
            )
            card["select"].setEnabled(not is_selected or can_resume)

    def _recommend_sounds(self, manual_sounds: list[dict] | None = None) -> None:
        job_id = self._selected_job_id
        if not job_id:
            return
        def research() -> str:
            with get_session_factory()() as db:
                run = SoundResearchAgent(get_settings(), get_storage()).recommend(
                    db, job_id, manual_sounds=manual_sounds or []
                )
                return run.id
        def finished(_run_id: str) -> None:
            self.status_bar.showMessage("Sound shortlist saved for this generated video.")
        self._submit(research, finished)

    def _add_manual_sound(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Add a Sound Found in an Official Platform Library")
        dialog.setMinimumWidth(520)
        form = QFormLayout(dialog)
        platform = QComboBox()
        platform.addItems(["Instagram Reels", "YouTube Shorts"])
        sound_name = QLineEdit()
        creator = QLineEdit()
        creator.setPlaceholderText("Artist or creator, if shown")
        source_url = QLineEdit()
        source_url.setPlaceholderText("Link to the track or official library entry")
        preview_url = QLineEdit()
        preview_url.setPlaceholderText("Optional official preview URL")
        duration = QLineEdit()
        duration.setPlaceholderText("Optional seconds")
        license_name = QLineEdit("Not confirmed")
        license_url = QLineEdit()
        attribution = QCheckBox("Attribution required")
        attribution_text = QLineEdit()
        legal_platforms = QLineEdit()
        legal_platforms.setPlaceholderText("Only platforms confirmed by the license")
        form.addRow("Platform:", platform)
        form.addRow("Sound name:", sound_name)
        form.addRow("Artist / creator:", creator)
        form.addRow("Original source link:", source_url)
        form.addRow("Preview link:", preview_url)
        form.addRow("Duration:", duration)
        form.addRow("License:", license_name)
        form.addRow("License link:", license_url)
        form.addRow("Attribution:", attribution)
        form.addRow("Attribution text:", attribution_text)
        form.addRow("Platforms listed as permitted:", legal_platforms)
        note = QLabel("The app will not download this sound or invent popularity figures. Rights entered here are not independently verified.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            duration_value = float(duration.text()) if duration.text().strip() else None
        except ValueError:
            QMessageBox.warning(self, "Sound details", "Duration must be a number of seconds.")
            return
        if not sound_name.text().strip() or not source_url.text().strip():
            QMessageBox.warning(self, "Sound details", "Enter a sound name and its original source link.")
            return
        self._recommend_sounds([{
            "platform": platform.currentText(), "sound_name": sound_name.text().strip(),
            "creator": creator.text().strip() or "Unknown creator", "source_url": source_url.text().strip(),
            "preview_url": preview_url.text().strip() or None, "duration_sec": duration_value,
            "license_name": license_name.text().strip() or "Not confirmed",
            "license_url": license_url.text().strip() or None, "attribution_required": attribution.isChecked(),
            "attribution_text": attribution_text.text().strip() or None,
            "legal_platforms": [value.strip().lower() for value in legal_platforms.text().split(",") if value.strip()],
            "usage_restrictions": "Manually entered candidate; rights are not independently verified. Check account, region, license, and destination platform before use.",
        }])

    def _preview_sound(self, index: int) -> None:
        if index >= len(self._sound_card_rows):
            return
        recommendation = self._sound_card_rows[index]
        if recommendation.source_type == "local":
            storage_key = (recommendation.analysis_json or {}).get("storage_key")
            local_path = self._resolve_storage_preview(storage_key)
            if local_path:
                self._sound_player.setSource(QUrl.fromLocalFile(str(local_path)))
            else:
                self.status_bar.showMessage("The local audio preview is unavailable in this storage backend.")
                return
        elif recommendation.preview_url:
            self._sound_player.setSource(QUrl(recommendation.preview_url))
        else:
            return
        self._sound_player.play()

    def _select_sound(self, index: int) -> None:
        if index >= len(self._sound_card_rows):
            return
        recommendation = self._sound_card_rows[index]
        run_id = next((run.id for run in self._snapshot.project_photo_sound_runs.values()
                       if any(item.id == recommendation.id for item in run.recommendations)), None)
        if not run_id:
            return
        def select() -> tuple[str, str]:
            with get_session_factory()() as db:
                run = SoundResearchAgent.select(db, run_id, recommendation.id)
                edit = FinalVideoEditorAgent(get_settings(), get_studio_config(), get_storage()).edit_job(
                    db, run.job_id, sound_research_run_id=run.id
                )
                return edit.id, edit.status
        self._submit(select, lambda result: self.status_bar.showMessage(
            f"Agent 4 final edit: {result[1].replace('_', ' ')}."
        ))

    def _preview_audio_table_row(self, index) -> None:
        item = self.audio_table.item(index.row(), 0)
        asset = next((audio for audio in self._snapshot.audio
                      if item and audio.id == item.data(Qt.ItemDataRole.UserRole)), None)
        local_path = self._resolve_storage_preview(asset.storage_key) if asset else None
        if local_path:
            self._sound_player.setSource(QUrl.fromLocalFile(str(local_path)))
            self._sound_player.play()

    def _prepare_photo_motion_prompt(self) -> None:
        job_id = self._selected_job_id
        if not job_id:
            return

        def prepare():
            with get_session_factory()() as db:
                job = self._orch().prepare_photo_flow_handoff(db, job_id)
                return job.id

        def prepared(selected_job_id: str) -> None:
            self._selected_job_id = selected_job_id
            self.status_bar.showMessage("Motion prompt and persistent Google Flow handoff are ready.")

        self._submit(prepare, prepared)

    def _open_google_flow(self) -> None:
        QDesktopServices.openUrl(QUrl(FLOW_URL))

    def _on_project_changed(self, _index: int) -> None:
        self._selected_project_id = self.project_combo.currentData()
        self._selected_job_id = None
        self._selected_source_id = None
        self._request_refresh()

    def _run_photo_research(self, *, online: bool) -> None:
        category = self.research_cat.currentData()
        local = self.chk_local.isChecked() and not online
        pexels = online and self.chk_pexels.isChecked()
        unsplash = online and self.chk_unsplash.isChecked()
        origins = ([name for name, enabled in (("pexels", pexels), ("unsplash", unsplash)) if enabled]
                   if online else ["local_folder", "manual_upload"])
        if online and not (pexels or unsplash):
            QMessageBox.information(self, "Photo discovery", "Select Pexels or Unsplash to search online.")
            return

        def research():
            with get_session_factory()() as db:
                rows = self._orch().research_agent.recommend_photos(
                    db, category=category, include_local=local, include_pexels=pexels,
                    include_unsplash=unsplash, max_per_provider=40,
                )
                return [row.id for row in rows]

        def show_results(_ids):
            def load():
                return read_photo_recommendations(category=category, origins=origins)
            self.tasks.submit(load, self._display_photo_recommendations, self._display_photo_research_error)

        self._submit(research, show_results)

    def _scan_local_recommendations(self) -> None:
        self._run_photo_research(online=False)

    def _discover_online_recommendations(self) -> None:
        self._run_photo_research(online=True)

    def _display_photo_recommendations(self, rows: list[dict]) -> None:
        self._photo_recommendations = rows
        self._render_photo_recommendations()
        self._render_source_preview()
        self.status_bar.showMessage(f"Ranked {len(rows)} photo recommendations.")

    def _display_photo_research_error(self, message: str) -> None:
        self.status_bar.showMessage(f"Photo preview refresh failed: {message}")

    def _select_recommendations_for_project(self) -> None:
        project_id = self.project_combo.currentData()
        selected_rows = self.sources_table.selectionModel().selectedRows()
        if not project_id or not selected_rows:
            QMessageBox.information(self, "Select photos", "Choose a project and one or more photo recommendations.")
            return
        recommendation_ids = []
        for selected in selected_rows:
            item = self.sources_table.item(selected.row(), 1)
            if item:
                recommendation_ids.append(item.data(Qt.ItemDataRole.UserRole))

        def select():
            with get_session_factory()() as db:
                return self._orch().select_project_photos(
                    db, project_id, recommendation_ids=recommendation_ids
                )

        def selected(result):
            job_id, asset_ids = result
            self._selected_project_id = project_id
            self._selected_source_id = asset_ids[0] if asset_ids else None
            self._select_job(job_id)
            self.tabs.setCurrentIndex(1)
            self.status_bar.showMessage(
                f"Added {len(asset_ids)} photo(s) to the project. The first photo is saved as Agent 2's input."
            )

        self._submit(select, selected)

    def _import_source_photo(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Select Real Nature Photograph", "", "Images (*.jpg *.jpeg *.png *.webp)"
        )
        if not path_str:
            return
        src = Path(path_str)
        title = self.add_title.text().strip() or src.stem.replace("_", " ").title()
        cat = self.add_cat.currentData()
        attested = self.add_attest.isChecked()
        cand = RawPhotoCandidate(
            origin="manual_upload",
            local_path=src,
            category=cat,
            title=title,
            photographer="User Library",
            license_name="user_owned_or_licensed",
            usage_permitted=attested,
            is_ai_generated=False,
            is_synthetic_test_fixture=False,
            authenticity_verified=attested,
            authenticity_notes="Imported via desktop app.",
        )
        def ingest():
            with get_session_factory()() as db:
                _asset, err = self._orch().research_agent.ingest_single_file(db, src, cand)
                if err:
                    raise ValueError(f'Could not import photo: {err}')
                db.commit()
        def imported(_):
            self.add_title.clear()
            self.status_bar.showMessage(f"Imported photo '{title}' and cropped to 9:16.")
        self._submit(ingest, imported)

    def _open_new_job_dialog(self) -> None:
        dlg = NewJobDialog(self, self._snapshot.sources)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        def create():
            with get_session_factory()() as db:
                project, job = self._orch().create_project(db, auto_advance=False, **vals)
                return project.id, job.id
        def queued(result):
            project_id, job_id = result
            self._selected_project_id = project_id
            self._select_job(job_id)
            self.tabs.setCurrentIndex(1)
            self.status_bar.showMessage(f"Created project '{vals['title']}'. Scan and select photos to continue.")
        self._submit(create, queued)

    def _open_selected_queue_job(self) -> None:
        rows = self.queue_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.queue_table.item(rows[0].row(), 3).text()
        self._select_job(job_id)
        self.tabs.setCurrentIndex(2)

    def _on_job_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.jobs_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        self._select_job(job_id)

    def _select_job(self, job_id: str) -> None:
        self._selected_job_id = job_id
        self.job_detail_header.setText("Loading selected job...")
        self.job_preview_lbl.setText("Loading preview...")
        for button in (self.btn_job_approve_src, self.btn_job_approve_final, self.btn_job_copy_prompt,
                       self.btn_job_import_clip, self.btn_job_pause, self.btn_job_resume,
                       self.btn_job_stop, self.btn_job_retry, self.btn_job_open_video,
                       self.btn_flow_source, self.btn_flow_negative, self.btn_photo_prepare,
                       self.btn_photo_copy_prompt, self.btn_photo_copy_negative,
                       self.btn_photo_open_flow, self.btn_photo_import):
            button.setEnabled(False)
        self._request_refresh()

    def _render_job_detail(self, job_id: str | None) -> None:
        snap = self._snapshot
        if not job_id or snap.job_id != job_id:
            return
        j = next((item for item in snap.jobs if item.id == job_id), None)
        if not j:
            return
        plan, qa, runs = snap.plan, snap.qa.get(job_id), snap.runs
        for button in (self.btn_job_pause, self.btn_job_resume, self.btn_job_stop, self.btn_job_retry):
            button.setEnabled(True)

        err_txt = f" | Last error: {j.last_error}" if j.last_error else ""
        self.job_detail_header.setText(
            f"{j.title}  ·  stage={j.current_stage}  ·  status={j.status}  ·  provider={j.video_provider}{err_txt}"
        )
        self.btn_job_approve_src.setEnabled(j.current_stage == WorkflowStage.SOURCE_APPROVAL.value and j.status == JobStatus.AWAITING_APPROVAL.value)
        self.btn_job_approve_final.setEnabled(
            not j.project_id and j.current_stage == WorkflowStage.HUMAN_APPROVAL.value
            and j.status == JobStatus.AWAITING_APPROVAL.value and bool(qa and qa.passed)
        )
        self.btn_job_copy_prompt.setEnabled(plan is not None)
        self.btn_job_import_clip.setEnabled(j.video_provider == 'google_flow' and j.status in (JobStatus.AWAITING_DROPIN.value, JobStatus.FAILED.value, JobStatus.AWAITING_APPROVAL.value))
        flow_handoff = (snap.handoff or {}).get('handoff')
        self.btn_flow_source.setEnabled(bool(flow_handoff))
        self.btn_flow_negative.setEnabled(plan is not None)
        self.btn_job_open_video.setEnabled(bool(j.final_video_storage_key))

        if not snap.job_preview.isNull():
            self.job_preview_lbl.setPixmap(QPixmap.fromImage(snap.job_preview))
        else:
            self.job_preview_lbl.setText("No media preview")

        checks = (qa.report_json or {}).get("checks", []) if qa else []
        self.qa_table.setRowCount(len(checks))
        for r, c in enumerate(checks):
            self.qa_table.setItem(r, 0, QTableWidgetItem(str(c.get("name"))))
            self.qa_table.setItem(r, 1, QTableWidgetItem("PASS" if c.get("passed") else "FAIL"))
            self.qa_table.setItem(r, 2, QTableWidgetItem(str(c.get("measured"))))
            self.qa_table.setItem(r, 3, QTableWidgetItem(str(c.get("threshold"))))

        if plan:
            handoff = (
                f"=== GOOGLE FLOW MANUAL PROMPT (NO UNOFFICIAL/PAID API) ===\n"
                f"{plan.prompt_text}\n\n"
                f"NEGATIVE PROMPT:\n{plan.negative_prompt_text}\n\n"
                f"SOURCE IMAGE:\n{flow_handoff['source_path'] if flow_handoff else 'Handoff not prepared yet'}\n\n"
                f"EXPECTED DROP-IN:\n{get_settings().resolve_path(get_settings().manual_clips_dir) / (j.id + '.mp4')}\n\n"
                f"=== FULL MOTION PLAN JSON ===\n{json.dumps(plan.plan_json, indent=2)}"
            )
            self.prompt_text_view.setPlainText(handoff)
        else:
            self.prompt_text_view.setPlainText("Motion plan not generated yet.")

        self.stage_runs_table.setRowCount(len(runs))
        for r, sr in enumerate(runs):
            self.stage_runs_table.setItem(r, 0, QTableWidgetItem(sr.stage))
            self.stage_runs_table.setItem(r, 1, QTableWidgetItem(sr.agent_name))
            self.stage_runs_table.setItem(r, 2, QTableWidgetItem(f"#{sr.attempt}"))
            self.stage_runs_table.setItem(r, 3, QTableWidgetItem(sr.status))
            self.stage_runs_table.setItem(r, 4, QTableWidgetItem(str(sr.duration_ms or "—")))

    def _open_flow_source(self) -> None:
        if not self._selected_job_id:
            return
        job_id = self._selected_job_id
        def locate():
            with get_session_factory()() as db:
                _, metadata = latest_handoff(db, job_id)
                if not metadata:
                    raise ValueError('Prepare the Flow handoff first.')
                return str(verify_handoff(metadata['handoff'], job_id))
        self._submit(locate, lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    def _copy_flow_prompt(self, *, negative: bool = False) -> None:
        plan = self._snapshot.plan
        if plan and self._snapshot.job_id == self._selected_job_id:
            QGuiApplication.clipboard().setText(plan.negative_prompt_text if negative else plan.prompt_text)
            self.status_bar.showMessage("Copied Flow prompt to clipboard.")

    def _import_flow_clip(self) -> None:
        if not self._selected_job_id:
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Import Google Flow Video Clip", "", "Videos (*.mp4 *.mov *.mkv *.webm)"
        )
        if not path_str:
            return
        src = Path(path_str)
        job_id = self._selected_job_id
        def import_clip():
            with get_session_factory()() as db:
                queue_flow_clip(db, get_settings(), job_id, src)
            return src.name
        def imported(name):
            if self.worker.get_snapshot().state == 'stopped':
                self.worker.start()
            self.status_bar.showMessage(f'Imported {name}; background worker will normalize and inspect it.')
        self._submit(import_clip, imported)

    def _job_gate(self, gate: str, decision: ApprovalDecisionType) -> None:
        if not self._selected_job_id:
            return
        job_id = self._selected_job_id
        def approve():
            with get_session_factory()() as db:
                if gate == "source":
                    self._orch().record_source_approval(db, job_id, decision, notes='Approved in desktop GUI', auto_advance=False)
                else:
                    self._orch().record_human_approval(db, job_id, decision, notes='Approved in desktop GUI', auto_advance=False)
        self._submit(approve)

    def _job_control(self, action: str) -> None:
        if not self._selected_job_id:
            return
        job_id = self._selected_job_id
        def control_job():
            with get_session_factory()() as db:
                if action == "pause":
                    self._orch().pause_job(db, job_id)
                elif action == "resume":
                    self._orch().resume_job(db, job_id)
                elif action == "stop":
                    self._orch().stop_job(db, job_id)
                elif action == "retry":
                    self._orch().retry_job(db, job_id, auto_advance=False)
        self._submit(control_job, control=True)

    def _open_job_video(self) -> None:
        if not self._selected_job_id:
            return
        job_id = self._selected_job_id
        def locate():
            with get_session_factory()() as db:
                job = db.get(ProductionJob, job_id)
                path = self._resolve_storage_preview(job.final_video_storage_key if job else None)
                if not path:
                    raise ValueError('Video is not available in local storage.')
                return str(path)
        self._submit(locate, lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    def _open_selected_export_dir(self) -> None:
        rows = self.exports_table.selectionModel().selectedRows()
        if rows:
            if self.exports_table.item(rows[0].row(), 5).text() == 'invalid':
                self.status_bar.showMessage('This export failed integrity verification.')
                return
            _open_local_path(self.exports_table.item(rows[0].row(), 4).text())

    def _scan_audio(self) -> None:
        def scan():
            with get_session_factory()() as db:
                return len(scan_ambient_audio_folder(db, get_storage()))
        self._submit(scan, lambda count: self.status_bar.showMessage(f'Scanned ambient audio: {count} new file(s).'))

    def _toggle_win_startup(self, checked: bool) -> None:
        try:
            if checked:
                enable_startup(minimized=True)
                self.status_bar.showMessage("Windows startup enabled for this user.")
            else:
                disable_startup()
                self.status_bar.showMessage("Windows startup disabled.")
        except OSError as exc:
            QMessageBox.warning(self, "Windows Startup", str(exc))
        self._refresh_startup_info()

    def _refresh_startup_info(self) -> None:
        entries = list_matching_entries()
        from app.platform.win_startup import APP_VALUE_NAME
        command = entries.get(APP_VALUE_NAME)
        state = 'Enabled and valid' if command and startup_command_valid(command) else ('Needs repair' if command else 'Disabled')
        blocker = QSignalBlocker(self.chk_win_startup)
        self.chk_win_startup.setChecked(bool(command))
        del blocker
        self.startup_entries_lbl.setText(f"{state} | Current-user Run entries: {len(entries)}")

    def _load_settings_status(self) -> None:
        self._refresh_startup_info()
        p = get_settings().provider_status()
        self.cfg_status_lbl.setText(
            f"Database: {p['database']['backend']} (default local SQLite)\n"
            f"Storage: {p['storage']['backend']} (default local filesystem)\n"
            f"Video Provider: {p['video']['active_provider']} | Paid video APIs: {p['video']['paid_video_apis_enabled']}\n"
            "Publishing: disabled (export-only, human approval required)"
        )
