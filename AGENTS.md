## Project guidance

- The app is a Python/FastAPI service. Run `python -m pytest` after changes.
- By default, the app scans `/media/photos`; if that default mount is absent,
  it uses container-local `/data/photos`. The fallback is not persistent
  across container replacement unless storage is mounted for it.
- Compose runs without a photo mount by default; use `compose.photos.yaml` to
  mount an external photo directory.
- Optional daily/weekly scans are controlled by `DAILY_SCAN_ENABLED`,
  `DAILY_SCAN_SCHEDULE` (`@daily` or `@weekly`), and `DAILY_SCAN_TIME`
  (`HH:MM` in the container's `TZ` timezone); keep them disabled by default.
- At startup, compare the resolved photo-root path and its filesystem
  device/inode with the saved identity. Clear saved scan results when that
  identity changes; on first initialization, adopt existing results.
- Keep photo scanning read-only. File deletion must stay behind explicit
  confirmation and verify that the selected file is still an unchanged member
  of a duplicate group from the latest completed scan.
- Restrict filesystem access to the configured photo root. Do not accept
  arbitrary filesystem paths from API callers.
- Keep the photo directory, SQLite configuration data, and app code in their
  separate configured locations.
- Update `README.md` and `CHANGELOG.md` when user-visible behavior changes.
- Keep the Docker image buildable with `docker build .`; keep the Compose
  service bound to localhost unless access control is added.
