# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names.

- Increase **MAJOR** for a breaking change or a large new capability. Example:
  `14.3.2` → `15.3.2`.
- Increase **MINOR** for a compatible feature or security improvement. Example:
  `14.3.2` → `14.4.2`.
- Increase **PERFORMANCE** only for speed or resource-use improvements that
  do not change behavior. Example: `14.3.2` → `14.3.3`.

The current release is `14.4.0`. This release adds password-encrypted saved
cookie profiles and shares the session password flow with saved browser logins. On macOS, encrypted browser-login data and wrapped profile keys stay in Keychain. Security features use the minor component; the final component stays zero because this is not a performance-only update.
