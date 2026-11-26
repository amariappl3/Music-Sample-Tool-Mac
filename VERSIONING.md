# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names.

- Increase **MAJOR** for a breaking change or a large new capability. Example:
  `14.3.2` → `15.3.2`.
- Increase **MINOR** for a compatible feature or security improvement. Example:
  `14.3.2` → `14.4.2`.
- Increase **PERFORMANCE** only for speed or resource-use improvements that
  do not change behavior. Example: `14.3.2` → `14.3.3`.

The current release is `14.4.3` (`14.4.3_Mac`), the name you gave it: it adds no new
functions, but fixes, checks and hardens what `14.4.2` already did (silent
errors, the orphan-mpv cleanup, sign-out and keyring gaps, the mpv
CVE-2026-123095 guard, network errors read as sign-in problems), with leaner
comments and a beginner guide. `14.4.2` added lower sample rates (32k,
22.05k, 16k) and a channels choice (auto, stereo, mono); `14.4.1` added more
quality and sample-rate choices, the notes pop-out and outside editor,
archival note copies, note bundles and `cookies encrypt-old`.
`CHANGELOG.md` (next to `14.4.3.py`) has the full change log.
