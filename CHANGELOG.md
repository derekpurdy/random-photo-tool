## Unreleased

### Fixed

- Start scans without a `/media/photos` mount by using the container-local
  `/data/photos` directory.
- Detect photo-root identity changes at startup and clear stale scan results.
- Avoid slow startup cleanup when a photo-root identity changes.
- Prevent cached scan status from keeping the page polling after completion,
  and immediately recheck status when live results close.
- Avoid blocking the web server while loading large similar-image result sets.

### Added

- Paginate similar-photo matches 10 at a time with previous and next controls.
- Show cached SHA-256 hashes reused and new hash attempts when a scan completes.
- Add a current app screenshot to the README.
- Stream live identical and similar-photo results with previews during scans.
- Show EXIF capture dates, embedded keywords, and GPS coordinates on
  duplicate comparison cards.
- Reuse cached image metadata and hashes for unchanged files during rescans.
- Find visually similar photos with perceptual hashes, percentage scores, and
  an adjustable UI threshold.
- Add optional daily and weekly scans with configurable time and container
  timezone.
- Add a GitHub repository link to the main page footer.
- Add container-local timestamps to application and request logs.
- Log photo-root cleanup before it starts and after it completes.
- Initial Dockerized web app for finding duplicate files in a mounted photo
  directory.
- Image-only duplicate gallery with previews, file details, and confirmed
  deletion of unchanged duplicate images.
- SQLite persistence in the mounted `config/` directory.
- GitHub Actions workflow for running tests and building the Docker image.

### Changed

- Rename `DAILY_SCAN_ENABLED` to `AUTO_SCAN_ENABLED` for scheduled scans.
- Rename `DAILY_SCAN_TIME` to `AUTO_SCAN_TIME` for consistency.
- Rename `DAILY_SCAN_SCHEDULE` to `AUTO_SCAN_SCHEDULE`.
