# Phase 3 — Google Flow integration

## Result

Implemented the manual-assisted workflow on `phase-3-google-flow`, based on the Phase 2 branch. The database schema and existing worker ownership and cancellation mechanisms remain in place. The worker polling loop now checks for Flow downloads.

## Workflow

1. Approve a permitted, verified source photograph in the desktop app.
2. Select the job, open the source image and Google Flow, and copy the motion prompt. The negative prompt is available separately.
3. Upload the image and prompt manually in Flow. Download the result and select it with **Import Google Flow Clip…**, or place it in the configured manual clips folder as `<job_id>.mp4`.
4. The worker validates and normalizes the clip, then runs the existing OpenCV inspection. A passing inspection and a human approval of that specific video are required for export.

Originals remain in object storage. A job-specific copy of the original, the vertical handoff image and a JSON manifest are stored in the `flow/<job_id>/` directory beside the configured manual clips directory. The manifest and database retain checksums, source and plan identifiers, prompts and the Flow URL.

## Validation and safeguards

- Automatic matching requires exactly one supported filename matching the job ID and a stable file for at least three seconds. Ambiguous or differently named downloads require manual selection.
- Imports are snapshotted, checked against the handoff time, and deduplicated by SHA-256. A filename identifying another job is rejected. Manual selection is an explicit association by the user, with source similarity checked by QA.
- FFprobe checks the container and video duration, vertical aspect ratio, minimum 720×1280 resolution and 20–60 fps. FFmpeg decodes the full video before normalization.
- Existing QA checks camera translation, zoom, rotation, composition and other visual defects. Failed QA cannot be approved for Flow export. Export checks that approval still refers to the current video and inspection.
- Flow uses deterministic prompt preparation and OpenCV QA without paid vision calls. Paid video provider selection is disabled. No unofficial Flow API, login automation or automatic publishing was added.

## Test results

The final isolated Windows pytest run completed with **38 passed, 0 failed, 0 skipped** in **193.96 seconds**. This includes 18 new Flow test cases and 20 existing cases. Tests used local temporary SQLite and storage, with no production database or credentials.

One existing dependency warning remains: Starlette reports that its HTTPX test client integration is deprecated. No test failed because of it.

The full log and JUnit results are in the backup directory under `p3verified/pytest.log` and `p3verified/results.xml`.

## Verification limits

Tests exercised local handoffs, FFmpeg decoding and normalization, OpenCV inspection, the upload endpoint, and the existing desktop and worker tests. A live Google Flow account and browser download were not tested. Flow access and any service-side credits depend on the user's Google account.

Phase 4 has not started.
