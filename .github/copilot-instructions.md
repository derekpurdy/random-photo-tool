## Repository overview

This repository contains a Dockerized FastAPI app that scans images under
`/media/photos`, falling back to container-local `/data/photos` when the
default mount is absent. It persists scan results in `/config` and presents
duplicate images in a browser UI.

## Engineering expectations

- Run `python -m pytest` for Python changes.
- Keep scan behavior non-destructive. A file may be deleted only through the
  explicit delete endpoint after confirmation, only if it is in a duplicate
  group from the latest completed scan, and only after checking that its path,
  metadata, and SHA-256 still match the scan.
- Resolve scanned paths under the configured photo root; never expose an API
  that accepts an arbitrary server filesystem path.
- Preserve the read-write photo mount because confirmed deletion is a supported
  action when configured. Compose runs without a photo mount by default;
  `compose.photos.yaml` adds an external photo bind mount. Bind the web port
  to localhost by default.
- Scheduled scans are optional and disabled by default. Use
  `DAILY_SCAN_ENABLED`, `DAILY_SCAN_SCHEDULE` (`@daily` or `@weekly`), and
  `DAILY_SCAN_TIME` (`HH:MM`, interpreted in container timezone `TZ`) to
  configure them.
- Compare the resolved photo-root path and its filesystem device/inode with
  the saved identity at startup. Clear saved scan results when the identity
  changes; adopt existing results when no identity has been recorded yet.
- Keep database artifacts out of Git and stored in the mounted `config/`
  directory.
- Update user documentation and the changelog for user-visible changes.
