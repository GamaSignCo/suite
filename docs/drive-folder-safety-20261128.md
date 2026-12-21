# Drive folder safety and file drops

## Scope

This change keeps the File-based Drive storage model.
It does not introduce Storage v2 or repair existing duplicate records.

Folder creation locks the parent row before it checks current sibling names.
Names remain case-sensitive.
Callers own transaction retries.
Hooks do not restart or commit caller transactions.

Storage mutations reject ambiguous shared paths and external descendant references.
Moves do not adopt existing directories or overwrite untracked destinations.
Failed WebDAV COPY cleanup processes children first and removes only empty folder shells.

Permanent deletion preserves replacement files at reused original paths.
Children carried inside a local trash directory do not delete their original destinations.
Their thumbnails still receive cleanup.
Repeated deletion of Removed records does not delete replacement files.
Recursive deletion calls each child's public method so downstream permission mixins still run.
The local trash context remains scoped to that call.

## Schema prerequisite

The `suite_drive_url_anomaly` generated column and composite index are required.
The existing-site patch creates them during migration.
The install hook also prepares them for fresh sites.
Preparation checks existing definitions and refuses unexpected manual definitions.
Applying preparation again does not run DDL.

Do not deploy only the Python controller files.
Plan and authorize schema preparation before deployment.

## Empty-area file drops

ScrollArea places content inside an intrinsic-height wrapper.
Short folder content does not cover the whole visible viewport.
The old uploader listened only on that content wrapper.
Drops in blank viewport space could not reach its listeners.

The uploader now listens on the nearest ScrollArea viewport.
Non-scrolling panes keep their content wrapper as the drop target.
The sidebar and other shell areas remain outside the drop target.
Upload endpoints, chunk options, parent assignment, and server permissions do not change.

## Verification

- Final native Frappe/Suite acceptance: 101 tests passed, with no failures, errors, or skips.
- The child permission-override control failed before the integration correction and passed after it.
- Offline storage and thumbnail acceptance: 60 tests passed.
- Uploader regression acceptance: nine tests passed with real Dropzone listeners.
- Before the frontend fix, three uploader cases failed and six passed.
- A Chromium fixture checked empty and populated folders in desktop and mobile layouts.
- All four original browser layouts rejected center drops.
- All four corrected layouts queued one file with the expected folder parent.
- Toolbar drops, outside-area exclusion, and listener cleanup passed.
- Browser transport was disabled. The fixture did not write to ERP.

The native lab used Frappe 16.56.0, Python 3.14.6, and MariaDB 11.8.6.
It installed only Frappe and Suite.
All private database and Redis processes stopped after acceptance.

The indexed guard measured a 2.77 ms median with 30,000 unrelated normal URLs.
The previous scan measured a 270.76 ms median with the same population.
At 100,000 normal URLs, the indexed median was 2.83 ms.
These results do not cover large exceptional-URL populations or long shared index prefixes.

## Remaining limits

The full production application stack, real S3 storage, and authenticated external HTTPS WebDAV remain untested.
The browser fixture checks layout hit targets and queue behavior, not a complete authenticated server upload.
Filesystem aliases and full filesystem/database atomicity remain outside the verified coverage.

This work does not change production data or start a Nextcloud migration.
Publication and deployment require separate authorization.
