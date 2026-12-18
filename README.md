# Punch Board · Koh Samui

The collector runs continuously on Linux. It opens YouTube Live with the Streamlink Python API, falls back to yt-dlp, and uses FFmpeg to decode six frames per second, even when nobody has the leaderboard open. The Python process searches for red seven-segment digits inside the fixed tarp area. It stores scores and timestamps in local SQLite, exports JSON, and pushes changed rankings to GitHub Pages. No video is uploaded. The supplied daytime reference is a static public page cover and test fixture.

## Update an existing collector on lamai270

Run in the main Git checkout, outside the nested site/ directory. Keep only one publisher active.

    git pull --ff-only origin main
    .venv/bin/python -m pip install -r requirements.txt
    systemctl --user restart punch-board
    journalctl --user -fu punch-board

The default `--backend auto` tries Streamlink first. It prefers 1080p then 720p, with best available as a fallback. If the reader fails, ends or FFmpeg stops producing bytes for 35 seconds, the collector switches to yt-dlp. When that connection ends, it retries Streamlink after a delay of 5–180 seconds. Each connection starts a fresh punch detector. Local clips bypass both readers.

To test a single backend, run `.venv/bin/python collector.py --probe --backend streamlink` or replace `streamlink` with `yt-dlp`. To pin a service backend, append the flag to the OPTIONS value in .state/options, preserving calibration, and restart the service. Confirm the selected backend in the “Receiving video via” log entry.

## Install on lamai270

Extract the ZIP into a new directory outside any other Git checkout. Use a user session with systemd. The scripts target the GitHub account alx. Use Python 3.10+ and a recent Node runtime (22+ recommended for yt-dlp).

    sudo apt install python3-venv ffmpeg git gh nodejs
    gh auth status
    # If needed, use gh auth login and select GitHub.com and HTTPS.
    bash setup.sh

This creates a **public** alx/samui-punch-board repository, pushes the collector and web template on main, publishes site/ on gh-pages, enables Pages and starts punch-board.service for your user. The GitHub account needs permission to create repositories and configure Pages. It will not adopt an unrelated existing repository or force a push. Rerun setup in the original directory after resolving any error. Keep this directory in place. If GitHub Pages is disabled by account settings, enable branch gh-pages and root / in Settings → Pages.

- https://alx.github.io/samui-punch-board/
- https://alx.github.io/samui-punch-board/scores.json
- https://samui-punch-board-9u.goldenphlox17.chatgpt.site/?feed=github

The last link is a read-only view in the private board. Its private browser-entered scores remain separate. Pages may take several minutes to publish. The collector checks for changes every five seconds locally, pushes at most once per five minutes and retries failed pushes. The page polls every 30 seconds. A successful JSON fetch does not imply the camera is online.

## Check the live stream before publishing

    python3 -m venv .venv
    .venv/bin/python -m pip install -U -r requirements.txt
    .venv/bin/python collector.py --probe

Press Ctrl+C to stop. Probe never inserts or pushes scores. Inspect .state/crop.png at night. It shows a 338 × 293 crop corresponding to x=69.3–88.3%, y=6–35.3% on the full frame. You can also use --probe --source clip.mp4. A covered machine should yield no reading. YouTube HTTP 403 or missing formats means the live feed could not be resolved. Check that the URL plays from your network and update Streamlink and yt-dlp with the pip command. The service reconnects with backoff.

## Calibrate on lamai270

Default three-digit mode uses the fixed camera geometry measured from the open machine. The reader samples all 21 segments of the tall score digits using the tilt and spacing measured from a frame showing 888. The smaller idle display uses separate points. The 338 × 293 crop has three idle cells near (117, 218), (134, 217) and (150, 215). The idle zero may be centred or right-aligned. Each zero is matched to its nearest cell before computing the panel offset. Old files that used the middle zero as the units digit are corrected in memory on startup. Two illuminated lamp regions can confirm opening even when the digits are unreadable. A panel light alone never records a punch.

The full-size layout is enabled by default. To check a saved frame with all three eights lit, run the following command. Green circles show the 21 score samples. Orange dots mark the smaller probes when a zero is detected. Add --apply to save the alignment and restart the service afterwards.

    .venv/bin/python calibrate.py --reference 888 --image /path/to/888.webp

For a new camera alignment, wait for the machine to idle at a single illuminated zero. Run from the repository root with the service running. The script opens a separate ten-second stream, samples twice a second and never publishes, records scores or restarts services.

    .venv/bin/python calibrate.py --apply && systemctl --user restart punch-board
    journalctl --user -fu punch-board

Live calibration requires at least five matching readings of the selected reference. Fit is limited to ±6 pixels horizontally and ±7 vertically around each cell. Failure leaves the previous configuration untouched. If needed, use --seconds 30 or --backend yt-dlp. The script adjusts translation only. Changes to scale, perspective or digit spacing need a new reference.

Omit --apply for a preview. The local .state/calibration.png marks the lamps, score box and digit sample points. For a saved 16:9 screenshot or a raw 338 × 293 crop, one verified reference is sufficient.

    .venv/bin/python calibrate.py --image .state/crop.png
    cat .state/options
    .venv/bin/python collector.py --probe

The collector reads .state/calibration.json on startup. Remove any old --box, --scan or --digits 4 override from .state/options to use the calibrated decoder. Preserve unrelated options. To revert to the built-in centre, run .venv/bin/python calibrate.py --reset and restart the service. The old cluster algorithm remains available via --scan. Manual --box X Y WIDTH HEIGHT still uses the original rectangular reader.

A score needs a visible zero reset or at least two rising transitions, then at least 1.4 seconds of stable digits with eight or more matching readings. Up to two unreadable frames are tolerated. A different number restarts confirmation. Consecutive identical scores need a new play sequence. Blinking, occlusion, rapid transitions or an idle animation can cause missed or spurious punches. Verify with a real nighttime clip before trusting the rankings. Timestamps reflect detection time including stream delay.

## Operate

    systemctl --user status punch-board
    journalctl --user -fu punch-board
    systemctl --user disable --now punch-board
    loginctl enable-linger "$USER"  # optional, to keep running after logout

The computer must stay awake. Git uses the local gh login. If the desktop keyring is locked after logout, commits can queue until credentials are available. Keep a single writer. Never edit site/scores.json on GitHub since it is generated. If a non-fast-forward push fails, review site/ with git fetch and git status before reconciling changes. No credentials are embedded in the code.

Back up .state/scores.db. It is the authoritative full history, excluded from Git. JSON contains the top 50 for today and all time, counts, Bangkok day and lastPunch in Unix milliseconds. The daily board clears at 10:00 ICT. Each session spans midnight. The day field names the date the session began, and temporary closures only change availability. Availability updates are batched alongside new scores. For local-only collection use .venv/bin/python collector.py without --push, then serve site/ with python3 -m http.server 8000 --directory site. Run .venv/bin/python -m unittest -v for offline tests.

## Review LED readings

In automatic three-digit mode, the reader moves the entire segment grid up to three pixels in each direction and samples the green channel inside bright red LEDs. A cutoff relative to the brightest strokes separates illuminated segments from glare. Ambiguous segments are rejected. If the synchronized player view gives a different readable value, that sample cannot confirm a punch. The player check is skipped when photos are disabled, in probe mode and for manual boxes or scan mode.

To check existing scores against their photos, run this read-only report from the collector checkout.

    .venv/bin/python audit_scores.py

Inspect each flagged JPEG before editing. A photo can be ambiguous, and older photos taken before confirmation can show an intermediate number. Scores without photos are skipped. Back up the database before applying reviewed changes. Substitute the actual UUID and scores below.

    sqlite3 .state/scores.db ".backup '.state/before-review.db'"
    .venv/bin/python audit_scores.py --fix UUID:OLD:NEW

Repeat --fix in one command for an atomic batch. Every old score must match SQLite and the revised reader must confirm each new value. The tool preserves photos and timestamps, recalculates record flags and leaves publication to the collector. The test data in led_samples.json contains only PNG crops of the LED area from the published December 18 photos.

## Recover a missed record

Run on the collector host using a full 16:9 screenshot with a verified final score and Thai local time. The command previews by default. Add --apply to store the score and a face-blurred player crop for publication by the running service. It refuses mismatched digits, duplicate scores within one minute and scores that were not daily records at the supplied time. Existing hits and images remain intact.

    .venv/bin/python recover.py screenshot.webp 882 '2026-12-18 21:21:02'

## Machine availability and punch photos

The collector samples the fixed machine crop once per second. Closing an open machine requires 30 consecutive observations of textured blue fabric. At startup six are sufficient. Recognizable digits or the uncovered illuminated panel over three samples indicate an open machine, including a zero display. An unreadable view eventually becomes unknown. This heuristic can be fooled by lighting or changing camera angles. A missing video signal does not count as a closure.

The JSON machine object has a state of closed, open or unknown and observedAt in Unix milliseconds. The collector reports changes on its next publish cycle and refreshes the observation about every ten minutes. The website ignores observations older than twenty minutes. Rankings stay visible through closures.

Every confirmed punch, including ties and lower scores, saves one JPEG of the player area from the frame confirming the final score. Both boards share the same photo. Only a strictly higher score earns a record flag. Select a thumbnail to enlarge it. Earlier photos remain unchanged. Scores without an existing photo cannot be backfilled automatically. All captures remain in SQLite and the captures directory even after leaving the top 50, so storage grows with every punch. If image processing fails, the score is still recorded.

Punch images are public on GitHub Pages and remain in Git history. Automatic blur covers detected frontal and profile faces but may miss faces, bystanders and other identifying details. Append --no-photos to OPTIONS in .state/options and restart the service to disable future captures. Only the current player frame is retained for capture. Back up .state/scores.db including its captures table.

When updating a running installation after website changes, stop punch-board, fast-forward both the main checkout and the nested site/ gh-pages checkout, install requirements.txt, then restart. OpenCV 4.x runs the bundled YuNet model locally.

## Hourly camera

The first available video frame in each Thailand clock hour updates camera.jpg and camera.capturedAt (Unix milliseconds). A confirmed opening also refreshes the still immediately and triggers an early Git publish. This includes the first open reading after a restart and closed → unknown → open. Temporary signal loss while open does not trigger another opening capture. The latest image survives restarts in SQLite and ships with the next Git batch. No extra stream connection is needed. The website refreshes the still without interrupting playback and flags images older than 75 minutes. The static cover appears until the first capture. The same face blur and --no-photos option apply. The image is overwritten each hour and on opening, but old versions remain in public Git history.

The camera credit links to [The Real Samui Webcam](https://www.youtube.com/@TheRealSamuiWebcam). The embedded 96px channel avatar comes from the channel’s YouTube profile.

## Face blur

The [OpenCV Zoo YuNet model](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) is included in models/ under its [MIT license](models/LICENSE). The collector verifies the March 2023 ONNX file against its SHA-256 before use. No extra model download is needed. A missing or corrupt detector skips new images while retaining scores.

Hourly and punch photos use a 0.90 confidence threshold and compact oval masks. The collector preserves the configured --box or the recognized LED box from the matching frame. Keep calibration tight. Face detection can miss small, obscured or side-facing subjects, and anyone crossing the protected display area may remain visible. The first new frame after upgrading replaces the previous camera still. Existing record photos and Git history are unchanged.
