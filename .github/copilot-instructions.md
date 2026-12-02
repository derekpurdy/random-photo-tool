## Repository overview

This repository contains a Dockerized FastAPI app that scans images under
`/media/photos`, persists scan results in `/config`, and presents duplicate
images in a browser UI.

## Engineering expectations

- Run `python -m pytest` for Python changes.
- Keep scan behavior non-destructive. A file may be deleted only through the
  explicit delete endpoint after confirmation, only if it is in a duplicate
  group from the latest completed scan, and only after checking that its path,
  metadata, and SHA-256 still match the scan.
- Resolve scanned paths under the configured photo root; never expose an API
  that accepts an arbitrary server filesystem path.
- Preserve the read-write photo mount because confirmed deletion is a supported
  action. Bind the web port to localhost by default.
- Keep database artifacts out of Git and stored in the mounted `config/`
  directory.
- Update user documentation and the changelog for user-visible changes.
