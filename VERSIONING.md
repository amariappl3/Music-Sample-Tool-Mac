# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names. As a rule of thumb:

- **MAJOR**: a big change. Example: `14.3.2` → `15.3.2`.
- **MINOR**: a smaller tweak, such as a compatible feature or a security
  improvement. Example: `14.3.2` → `14.4.2`.
- **PERFORMANCE**: small fixes and performance increases. Example: `14.3.2` →
  `14.3.3`.

The current release is `14.4.4` (`14.4.4_Mac`). It adds no new functions. It
fixes and checks what `14.4.3` already did (the AcoustID check notes, the
pyacoustid lock, the refused-answer reason in playback failures, and the Mac
lock file). `14.4.3`, the review-fixes release (the name you gave it),
fixes, checks and hardens what `14.4.2` already did (silent errors, the
orphan-mpv cleanup, sign-out and keyring gaps, the mpv CVE-2026-123095
guard, network errors read as sign-in problems), with leaner comments and a
beginner guide. `14.4.2` added lower sample rates (32k, 22.05k, 16k) and a
channels choice (auto, stereo, mono); `14.4.1` added more quality and
sample-rate choices, the notes pop-out and outside editor, archival note
copies, note bundles and `cookies encrypt-old`. `CHANGELOG.md` (next to
`14.4.4.py`) has the full change log.
