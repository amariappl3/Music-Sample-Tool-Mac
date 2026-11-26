# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names.

- Increase **MAJOR** for a breaking change or a large new capability. Example:
  `14.3.2` → `15.3.2`.
- Increase **MINOR** for a compatible feature or security improvement. Example:
  `14.3.2` → `14.4.2`.
- Increase **PERFORMANCE** only for speed or resource-use improvements that
  do not change behavior. Example: `14.3.2` → `14.3.3`.

The current release is `14.4.2` (`14.4.2_Mac`), the name you gave it. It
builds on `14.4.1` with lower sample rates (32k, 22.05k, 16k) and a channels
choice (auto, stereo, mono) for smaller files on purpose; settings an encoder
cannot really give together are refused with the limit named. `14.4.1` added
more quality and sample-rate choices, the notes pop-out and outside editor,
archival note copies, note bundles, `cookies encrypt-old`, and fixes found
reviewing `14.4.0` (password-encrypted saved cookie profiles; on macOS the
wrapped profile keys and browser-login data stay in Keychain).
`CHANGELOG.md` (next to `14.4.2.py`) has the full change log.
