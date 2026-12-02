---
description: 'Safety and implementation rules for photo scanning and duplicate management'
applyTo: 'app/**/*.py, tests/**/*.py'
---

## Photo scanning and file operations

- Treat scan results as snapshots. Before deletion, verify the file is still a
  regular non-symlink image under the configured photo root and that its
  device, inode, size, modification time, and SHA-256 match the scan.
- Only allow deletion for files that are still members of a duplicate group
  from the latest completed scan.
- Keep scans read-only. Do not add automatic deletion, bulk deletion, or
  arbitrary path-based file operations.
- Surface unreadable or changed files as scan issues or explicit API errors.
- Cover scanner filtering and deletion safety with focused tests.
