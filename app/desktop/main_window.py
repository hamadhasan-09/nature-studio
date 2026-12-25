"""Main PySide6 desktop window for AI Nature Content Production Studio."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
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
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import get_settings, get_studio_config
from app.db.base import utcnow
from app.db.models import (
    AmbientAudioAsset,
    AuditEvent,
    ExportBundle,
    MotionPlanRecord,
    ProductionJob,
    QualityInspection,
    SourceAsset,
    StageRun,
)
from app.db.session import get_session_factory
from app.desktop.theme import create_studio_icon
from app.desktop.bridge import DesktopTaskRunner
from app.orchestrator.engine import MasterOrchestrator
from app.platform.win_startup import (
    build_startup_command,
    disable_startup,
    enable_startup,
    is_startup_enabled,
    list_matching_entries,
)
from app.providers.stock.base import RawPhotoCandidate
from app.schemas.domain import ApprovalDecisionType, JobStatus, WorkflowStage
from app.services.ambient_audio import scan_ambient_audio_folder
from app.services.flow_handoff import FLOW_URL, latest_handoff, queue_flow_clip, verify_handoff
from app.services.schedule_service import compute_schedule_status
from app.storage import get_storage
from app.storage.local import LocalObjectStorage
from app.worker.service import BackgroundWorkerService, WorkerSnapshot


def _open_local_path(path_str: str) -> None:
    p = Path(path_str)
    target = p if p.is_dir() else p.parent
    if target.exists() and hasattr(os, "startfile"):
        os.startfile(str(target))  # type: ignore[attr-defined]


class NewJobDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create Production Job")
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

        self.source_combo = QComboBox()
        self.source_combo.addItem("Auto-research from category", None)
        with get_session_factory()() as db:
            for a in db.query(SourceAsset).order_by(SourceAsset.created_at.desc()).all():
                if a.approval_status != "rejected":
                    self.source_combo.addItem(f"[{a.approval_status}] {a.title} ({a.category})", a.id)
        form.addRow("Source Photo:", self.source_combo)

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
            "source_asset_id": self.source_combo.currentData(),
            "video_provider": self.provider_combo.currentData(),
            "target_duration_sec": float(self.dur_spin.value()),
            "dry_run": self.dry_run_chk.isChecked(),
        }


class NatureStudioWindow(QMainWindow):
    """Native desktop UI; closing hides to tray while BackgroundWorkerService keeps running."""

    def __init__(self, worker: BackgroundWorkerService, on_explicit_quit) -> None:
        super().__init__()
        self.worker = worker
        self.tasks = DesktopTaskRunner(self)
        self._on_explicit_quit = on_explicit_quit
        self._allow_quit = False
        self._selected_job_id: str | None = None
        self._selected_source_id: str | None = None

        self.setWindowTitle("Nature Studio — Desktop Production Studio")
        self.setWindowIcon(create_studio_icon())
        self.resize(1280, 820)

        self._build_ui()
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

        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self.refresh_all)
        header.addWidget(btn_refresh)

        btn_new = QPushButton("+ New Job")
        btn_new.setObjectName("primary")
        btn_new.clicked.connect(self._open_new_job_dialog)
        header.addWidget(btn_new)
        root.addLayout(header)

        # Main tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_overview_tab(), "Overview")
        self.tabs.addTab(self._build_sources_tab(), "Sources & Research")
        self.tabs.addTab(self._build_jobs_tab(), "Production Jobs")
        self.tabs.addTab(self._build_exports_tab(), "Exports")
        self.tabs.addTab(self._build_audio_tab(), "Ambient Audio")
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

    def _build_sources_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        top = QHBoxLayout()
        # Research Agent controls
        res_box = QGroupBox("Research Agent (Local Inbox + Optional Stock APIs)")
        res_form = QFormLayout(res_box)
        self.research_cat = QComboBox()
        for c in get_studio_config().categories:
            self.research_cat.addItem(c.label, c.id)
        res_form.addRow("Category:", self.research_cat)
        self.chk_local = QCheckBox("Scan local inbox")
        self.chk_local.setChecked(True)
        self.chk_pexels = QCheckBox("Pexels API (if key set)")
        self.chk_unsplash = QCheckBox("Unsplash API (if key set)")
        res_form.addRow(self.chk_local)
        res_form.addRow(self.chk_pexels)
        res_form.addRow(self.chk_unsplash)
        btn_scan = QPushButton("Run Research Scan")
        btn_scan.setObjectName("primary")
        btn_scan.clicked.connect(self._run_research_scan)
        res_form.addRow(btn_scan)
        top.addWidget(res_box, 1)

        # Manual photo add
        add_box = QGroupBox("Add Real Photograph")
        add_form = QFormLayout(add_box)
        self.add_title = QLineEdit()
        self.add_cat = QComboBox()
        for c in get_studio_config().categories:
            self.add_cat.addItem(c.label, c.id)
        self.add_attest = QCheckBox("Confirm genuine photograph (not AI-generated)")
        self.add_attest.setChecked(True)
        btn_pick = QPushButton("Choose Image & Import…")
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
        self.sources_table = QTableWidget(0, 5)
        self.sources_table.setHorizontalHeaderLabels(["Title", "Category", "Origin", "Size", "Status"])
        self.sources_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sources_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sources_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources_table.itemSelectionChanged.connect(self._on_source_selected)
        left_lay.addWidget(self.sources_table)

        s_btns = QHBoxLayout()
        b_app = QPushButton("Approve Source")
        b_app.setObjectName("primary")
        b_app.clicked.connect(lambda: self._decide_selected_source(ApprovalDecisionType.APPROVED))
        b_rej = QPushButton("Reject Source")
        b_rej.setObjectName("danger")
        b_rej.clicked.connect(lambda: self._decide_selected_source(ApprovalDecisionType.REJECTED))
        b_dir = QPushButton("Open Photos Inbox")
        b_dir.clicked.connect(lambda: _open_local_path(str(get_settings().resolve_path(get_settings().photos_inbox_dir))))
        s_btns.addWidget(b_app)
        s_btns.addWidget(b_rej)
        s_btns.addWidget(b_dir)
        s_btns.addStretch()
        left_lay.addLayout(s_btns)
        split.addWidget(left)

        preview_box = QGroupBox("9:16 Source Preview")
        p_lay = QVBoxLayout(preview_box)
        self.source_preview_lbl = QLabel("Select a source photo")
        self.source_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source_preview_lbl.setMinimumSize(220, 320)
        self.source_meta_lbl = QLabel("")
        self.source_meta_lbl.setWordWrap(True)
        self.source_meta_lbl.setObjectName("muted")
        p_lay.addWidget(self.source_preview_lbl, 1)
        p_lay.addWidget(self.source_meta_lbl)
        split.addWidget(preview_box)
        split.setSizes([760, 320])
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

        self.exports_table = QTableWidget(0, 5)
        self.exports_table.setHorizontalHeaderLabels(["Title", "Version", "Platforms", "Fixture?", "Export Directory"])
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

        self.audio_table = QTableWidget(0, 4)
        self.audio_table.setHorizontalHeaderLabels(["Title", "Tags", "Duration (s)", "License"])
        self.audio_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.audio_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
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
        self.hide()
        self.status_bar.showMessage("Minimized to system tray — background worker continues running.")

    def prepare_for_quit(self) -> None:
        self._allow_quit = True
        self._refresh_timer.stop()
        self.tasks.begin_shutdown()

    # ---------------- Worker snapshot updates ----------------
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
        self._load_overview()
        if self.tabs.currentIndex() == 2:
            self._load_jobs()

    def refresh_all(self) -> None:
        self.apply_worker_snapshot(self.worker.get_snapshot())
        self._load_overview()
        self._load_sources()
        self._load_jobs()
        self._load_exports()
        self._load_audio()
        self._load_settings_and_audit()

    def _load_overview(self) -> None:
        sched = compute_schedule_status()
        self.sched_lbl.setText(
            f"Daily slot: {sched['daily_post_time']} ({sched['timezone']}) · "
            f"Approval window: {sched['approval_lead_minutes'][0]}–{sched['approval_lead_minutes'][1]} min prior · "
            f"State: {sched['state'].replace('_', ' ')}"
        )
        with get_session_factory()() as db:
            total_s = db.query(SourceAsset).count()
            app_s = db.query(SourceAsset).filter_by(approval_status="approved").count()
            pend_s = db.query(SourceAsset).filter_by(approval_status="pending").count()
            app_j = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_APPROVAL.value).count()
            drop_j = db.query(ProductionJob).filter_by(status=JobStatus.AWAITING_DROPIN.value).count()
            exp_c = db.query(ExportBundle).count()
            fail_j = db.query(ProductionJob).filter_by(status=JobStatus.FAILED.value).count()
            self.stat_labels["sources"].setText(f"{app_s} / {total_s}")
            self.stat_labels["pending_sources"].setText(str(pend_s))
            self.stat_labels["approvals"].setText(str(app_j))
            self.stat_labels["dropins"].setText(str(drop_j))
            self.stat_labels["exports"].setText(str(exp_c))
            self.stat_labels["failed"].setText(str(fail_j))

            q_jobs = db.query(ProductionJob).filter(
                ProductionJob.status.in_([JobStatus.AWAITING_APPROVAL.value, JobStatus.AWAITING_DROPIN.value])
            ).order_by(ProductionJob.updated_at.desc()).all()
            self.queue_table.setRowCount(len(q_jobs))
            for r, j in enumerate(q_jobs):
                gate = "Google Flow Drop-In" if j.status == JobStatus.AWAITING_DROPIN.value else j.current_stage.replace("_", " ").title()
                self.queue_table.setItem(r, 0, QTableWidgetItem(gate))
                self.queue_table.setItem(r, 1, QTableWidgetItem(j.title))
                self.queue_table.setItem(r, 2, QTableWidgetItem(j.category))
                self.queue_table.setItem(r, 3, QTableWidgetItem(j.id))

    def _load_sources(self) -> None:
        with get_session_factory()() as db:
            assets = db.query(SourceAsset).order_by(SourceAsset.created_at.desc()).all()
            self.sources_table.setRowCount(len(assets))
            for r, a in enumerate(assets):
                it = QTableWidgetItem(a.title)
                it.setData(Qt.ItemDataRole.UserRole, a.id)
                self.sources_table.setItem(r, 0, it)
                self.sources_table.setItem(r, 1, QTableWidgetItem(a.category))
                self.sources_table.setItem(r, 2, QTableWidgetItem(a.origin))
                self.sources_table.setItem(r, 3, QTableWidgetItem(f"{a.width}x{a.height}"))
                self.sources_table.setItem(r, 4, QTableWidgetItem(a.approval_status))

    def _on_source_selected(self) -> None:
        rows = self.sources_table.selectionModel().selectedRows()
        if not rows:
            return
        asset_id = self.sources_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        self._selected_source_id = asset_id
        with get_session_factory()() as db:
            a = db.get(SourceAsset, asset_id)
            if not a:
                return
            img_path = self._resolve_storage_preview(a.cropped_storage_key or a.storage_key)
            if img_path:
                pix = QPixmap(str(img_path)).scaled(240, 360, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self.source_preview_lbl.setPixmap(pix)
            else:
                self.source_preview_lbl.setText("Preview unavailable (non-local storage)")
            self.source_meta_lbl.setText(
                f"Origin: {a.origin} | License: {a.license_name}\n"
                f"Verified real: {a.authenticity_verified} | AI: {a.is_ai_generated}"
            )

    def _decide_selected_source(self, decision: ApprovalDecisionType) -> None:
        if not self._selected_source_id:
            return
        asset_id = self._selected_source_id
        def review():
            with get_session_factory()() as db:
                a = db.get(SourceAsset, asset_id)
                if not a:
                    raise ValueError('Source not found.')
                a.approval_status = 'approved' if decision == ApprovalDecisionType.APPROVED else 'rejected'
                a.approved_at = utcnow() if a.approval_status == 'approved' else None
                db.add(AuditEvent(actor='human', event_type='source_asset_reviewed', message=f"'{a.title}' -> {a.approval_status}"))
                db.commit()
        self._submit(review)

    def _run_research_scan(self) -> None:
        cat = self.research_cat.currentData()
        options = dict(include_local=self.chk_local.isChecked(), include_pexels=self.chk_pexels.isChecked(),
                       include_unsplash=self.chk_unsplash.isChecked())
        def scan():
            with get_session_factory()() as db:
                return self._orch().research_agent.run(db, category=cat, **options)
        def show_result(out):
            QMessageBox.information(self, 'Research Complete',
                f'Found: {out.candidates_found}\nIngested: {out.candidates_ingested}\nDuplicates skipped: {out.duplicates_skipped}')
        self._submit(scan, show_result)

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
        dlg = NewJobDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        def create():
            with get_session_factory()() as db:
                return self._orch().create_job(db, auto_advance=False, **vals).id
        def queued(job_id):
            self._selected_job_id = job_id
            if self.worker.get_snapshot().state == 'stopped':
                self.worker.start()
            self.tabs.setCurrentIndex(2)
            self.status_bar.showMessage(f"Queued job '{vals['title']}' for background worker.")
        self._submit(create, queued)

    def _load_jobs(self) -> None:
        with get_session_factory()() as db:
            jobs = db.query(ProductionJob).order_by(ProductionJob.created_at.desc()).all()
            self.jobs_table.setRowCount(len(jobs))
            selected_row = -1
            for r, j in enumerate(jobs):
                qa = db.query(QualityInspection).filter_by(job_id=j.id).order_by(QualityInspection.created_at.desc()).first()
                qa_str = "—" if not qa else f"{'PASS' if qa.passed else 'FAIL'} ({qa.overall_score})"
                it = QTableWidgetItem(j.title + (" [dry-run]" if j.dry_run else ""))
                it.setData(Qt.ItemDataRole.UserRole, j.id)
                self.jobs_table.setItem(r, 0, it)
                self.jobs_table.setItem(r, 1, QTableWidgetItem(j.category))
                self.jobs_table.setItem(r, 2, QTableWidgetItem(j.current_stage))
                self.jobs_table.setItem(r, 3, QTableWidgetItem(j.status))
                self.jobs_table.setItem(r, 4, QTableWidgetItem(j.video_provider))
                self.jobs_table.setItem(r, 5, QTableWidgetItem(qa_str))
                self.jobs_table.setItem(r, 6, QTableWidgetItem(j.id[:8]))
                if j.id == self._selected_job_id:
                    selected_row = r
            if selected_row >= 0:
                self._render_job_detail(self._selected_job_id)

    def _open_selected_queue_job(self) -> None:
        rows = self.queue_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.queue_table.item(rows[0].row(), 3).text()
        self._selected_job_id = job_id
        self.tabs.setCurrentIndex(2)
        self._render_job_detail(job_id)

    def _on_job_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.jobs_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        self._selected_job_id = job_id
        self._render_job_detail(job_id)

    def _render_job_detail(self, job_id: str | None) -> None:
        if not job_id:
            return
        with get_session_factory()() as db:
            j = db.get(ProductionJob, job_id)
            if not j:
                return
            asset = db.get(SourceAsset, j.source_asset_id) if j.source_asset_id else None
            plan = db.query(MotionPlanRecord).filter_by(job_id=j.id).order_by(MotionPlanRecord.version.desc()).first()
            qa = db.query(QualityInspection).filter_by(job_id=j.id).order_by(QualityInspection.created_at.desc()).first()
            runs = db.query(StageRun).filter_by(job_id=j.id).order_by(StageRun.started_at.asc()).all()

            err_txt = f" | Last error: {j.last_error}" if j.last_error else ""
            self.job_detail_header.setText(
                f"{j.title}  ·  stage={j.current_stage}  ·  status={j.status}  ·  provider={j.video_provider}{err_txt}"
            )
            self.btn_job_approve_src.setEnabled(j.current_stage == WorkflowStage.SOURCE_APPROVAL.value and j.status == JobStatus.AWAITING_APPROVAL.value)
            self.btn_job_approve_final.setEnabled(j.current_stage == WorkflowStage.HUMAN_APPROVAL.value and j.status == JobStatus.AWAITING_APPROVAL.value and (j.video_provider != 'google_flow' or bool(qa and qa.passed)))
            self.btn_job_copy_prompt.setEnabled(plan is not None)
            self.btn_job_import_clip.setEnabled(j.video_provider == 'google_flow' and j.status in (JobStatus.AWAITING_DROPIN.value, JobStatus.FAILED.value, JobStatus.AWAITING_APPROVAL.value))
            _, flow_metadata = latest_handoff(db, j.id)
            flow_handoff = (flow_metadata or {}).get('handoff')
            self.btn_flow_source.setEnabled(bool(flow_handoff))
            self.btn_flow_negative.setEnabled(plan is not None)
            self.btn_job_open_video.setEnabled(bool(j.final_video_storage_key))

            preview_key = j.thumbnail_storage_key or (asset.cropped_storage_key if asset else None) or (asset.storage_key if asset else None)
            prev_path = self._resolve_storage_preview(preview_key)
            if prev_path:
                pix = QPixmap(str(prev_path)).scaled(200, 290, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self.job_preview_lbl.setPixmap(pix)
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
        if not self._selected_job_id:
            return
        with get_session_factory()() as db:
            plan = db.query(MotionPlanRecord).filter_by(job_id=self._selected_job_id).order_by(MotionPlanRecord.version.desc()).first()
            if plan:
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
        with get_session_factory()() as db:
            j = db.get(ProductionJob, self._selected_job_id)
            p = self._resolve_storage_preview(j.final_video_storage_key if j else None)
            if p and hasattr(os, "startfile"):
                os.startfile(str(p))  # type: ignore[attr-defined]

    def _load_exports(self) -> None:
        with get_session_factory()() as db:
            bundles = db.query(ExportBundle).order_by(ExportBundle.created_at.desc()).all()
            self.exports_table.setRowCount(len(bundles))
            for r, b in enumerate(bundles):
                m = b.manifest_json or {}
                is_fix = bool((m.get("video") or {}).get("is_synthetic_test_fixture", False))
                self.exports_table.setItem(r, 0, QTableWidgetItem(str(m.get("title") or b.job_id)))
                self.exports_table.setItem(r, 1, QTableWidgetItem(f"v{b.version}"))
                self.exports_table.setItem(r, 2, QTableWidgetItem(", ".join(b.platforms or [])))
                self.exports_table.setItem(r, 3, QTableWidgetItem("YES (do not post)" if is_fix else "No"))
                self.exports_table.setItem(r, 4, QTableWidgetItem(b.local_export_dir))

    def _open_selected_export_dir(self) -> None:
        rows = self.exports_table.selectionModel().selectedRows()
        if rows:
            _open_local_path(self.exports_table.item(rows[0].row(), 4).text())

    def _load_audio(self) -> None:
        self.audio_hint_lbl.setText(f"Ambient audio folder: {get_settings().resolve_path(get_settings().ambient_audio_dir)}")
        with get_session_factory()() as db:
            items = db.query(AmbientAudioAsset).order_by(AmbientAudioAsset.created_at.desc()).all()
            self.audio_table.setRowCount(len(items))
            for r, a in enumerate(items):
                self.audio_table.setItem(r, 0, QTableWidgetItem(a.title))
                self.audio_table.setItem(r, 1, QTableWidgetItem(", ".join(a.category_tags or [])))
                self.audio_table.setItem(r, 2, QTableWidgetItem(str(a.duration_sec)))
                self.audio_table.setItem(r, 3, QTableWidgetItem(a.license_name))

    def _scan_audio(self) -> None:
        def scan():
            with get_session_factory()() as db:
                return len(scan_ambient_audio_folder(db, get_storage()))
        self._submit(scan, lambda count: self.status_bar.showMessage(f'Scanned ambient audio: {count} new file(s).'))

    def _toggle_win_startup(self, checked: bool) -> None:
        if checked:
            enable_startup(minimized=True)
            self.status_bar.showMessage("Enabled Windows startup (HKCU\\...\\Run, minimized to tray).")
        else:
            disable_startup()
            self.status_bar.showMessage("Disabled Windows startup.")
        self._refresh_startup_info()

    def _refresh_startup_info(self) -> None:
        entries = list_matching_entries()
        self.startup_entries_lbl.setText(f"HKCU Run entries matching app: {len(entries)} ({', '.join(entries.keys()) or 'none'})")

    def _load_settings_and_audit(self) -> None:
        self._refresh_startup_info()
        p = get_settings().provider_status()
        self.cfg_status_lbl.setText(
            f"Database: {p['database']['backend']} (default local SQLite; Neon optional via DATABASE_URL)\n"
            f"Storage: {p['storage']['backend']} (default local filesystem; S3/R2 optional)\n"
            f"Video Provider: {p['video']['active_provider']} (Google Flow manual-assisted; paid APIs enabled: {p['video']['paid_video_apis_enabled']})\n"
            f"Publishing: disabled (export-only, human approval required)"
        )
        with get_session_factory()() as db:
            events = db.query(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(100).all()
            self.audit_table.setRowCount(len(events))
            for r, e in enumerate(events):
                self.audit_table.setItem(r, 0, QTableWidgetItem(e.created_at.isoformat()[:19]))
                self.audit_table.setItem(r, 1, QTableWidgetItem(e.actor))
                self.audit_table.setItem(r, 2, QTableWidgetItem(e.event_type))
                self.audit_table.setItem(r, 3, QTableWidgetItem(e.message))
