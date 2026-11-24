# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names.

- Increase **MAJOR** for a breaking change or a large new capability. Example:
  `14.3.2` → `15.3.2`.
- Increase **MINOR** for a compatible feature or security improvement. Example:
  `14.3.2` → `14.4.2`.
- Increase **PERFORMANCE** only for speed or resource-use improvements that
  do not change behavior. Example: `14.3.2` → `14.3.3`.

The current release is `14.4.1` (`14.4.1_Mac`), the name you gave it. It
builds on `14.4.0` (password-encrypted saved cookie profiles; on macOS the
wrapped profile keys and browser-login data stay in Keychain) with more
download quality and sample-rate choices, the notes pop-out and outside editor,
archival note copies, note bundles, `cookies encrypt-old`, and fixes found
reviewing `14.4.0`. By the rule above it is a minor (feature and security)
release; the last part counts the follow-up release on top of `14.4.0`.
`ytmusic_cli/__init__.py` has the full change log.
