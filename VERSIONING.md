# Version naming

Use `MAJOR.MINOR.PERFORMANCE` for the three-part version used by the entry
file and stress-test names. As a rule of thumb:

- **MAJOR**: a big change. Example: `14.3.2` → `15.3.2`.
- **MINOR**: a smaller tweak, such as a compatible feature or a security
  improvement. Example: `14.3.2` → `14.4.2`.
- **PERFORMANCE**: small fixes and performance increases. Example: `14.3.2` →
  `14.3.3`.

The current release is one version with a name for each copy: `15.5.0_Linux` on Linux and `15.5.0_Mac` on the Mac, the same again. `15.5.0` adds the Settings Apply/Revert buttons for your overrides file and the security review fixes (see CHANGELOG.md). `15.4.6` starts the first track faster (mpv starts while the yt-dlp launcher is tested), reports a track that fails at once instead of after 25 s per attempt, and reads a new sign-in faster (the Linux copy did this in `15.4.5`). `15.4.5` makes sign-in on a Mac faster: Apple's signature checks run once, right before the chosen browser starts, not also when the menu is built. `15.4.4` makes playback work again (mpv's yt-dlp chooses its own YouTube client; the forced android client gave "Requested format is not available") and lets an update run from a folder with a `venv/` inside (the venv's own links are no longer refused). `15.4.3` fixes two self-check tests that failed on real Macs (the live Keychain checks and a system Python with folders others can change); the program itself is unchanged. `15.4.2` fixes installing from your own lock file when a library spells its version with a leading zero (yt-dlp 2026.12.06), and README.md and QUICK START.md now explain your own settings and lock file step by step. `15.4.1` brings the Linux copy's 15.4.0 and 15.4.1 to the Mac: Google Drive upload (the sign-in is kept in the macOS Keychain), your own overrides file and lock, secret redaction in every output, the retry-or-skip question for failed uploads, a guard against a skip that could leave mpv silent, a fix for notes saved over a newer version, and faster commands. `15.1.3` brought the Mac copy level with the Linux copy's 15.1.1 review fixes: putting a file back never overwrites one that took its name (download undo and notes-bundle import too), `--json` never asks a question, and `help queue` lists podcasts. `15.1.1` makes updates accept only ssh signatures from `update-signers`, makes the launcher executable again, and fixes episode IDs, episode folders and the leftover sweep on drives without hard links. `15.1.0` added podcasts and episodes. `15.0.2` hardens input checks, file reads, the Mac Keychain backend check and system-tool links, makes Ctrl-C cancel queued parallel downloads, and adds regression tests (see `CHANGELOG.md`). `15.0.1` marks a track whose stream link yt-dlp refused (in `queue list` and the window, with a saved log), makes `help` show the real version and corrects the "Called by" lines. `14.4.7` splits the five most complex functions into short ones with the same behaviour, narrows five broad exception handlers and makes one start-up warning name its real cause. `14.4.6` audited every broad exception handler and fixed two faults in the background downloader's bookkeeping. `14.4.5` added one launcher
command (`./ytmusic launcher dev-tools`, which installs the self-check's tools) and split three long pieces of code into smaller files. `14.4.4` (one version with a name for each copy, `14.4.4_Linux` and `14.4.4_Mac`) added no new functions. It
fixed and checked what `14.4.3` already did (the AcoustID check notes, the
pyacoustid lock, the refused-answer reason in playback failures, and the Mac
lock file). `14.4.3`, the review-fixes release (the name you gave it),
fixes, checks and hardens what `14.4.2` already did (silent errors, the
orphan-mpv cleanup, sign-out and keyring gaps, the mpv CVE-2026-123095
guard, network errors read as sign-in problems), with leaner comments and a
beginner guide. `14.4.2` added lower sample rates (32k, 22.05k, 16k) and a
channels choice (auto, stereo, mono); `14.4.1` added more quality and
sample-rate choices, the notes pop-out and outside editor, archival note
copies, note bundles and `cookies encrypt-old`. `CHANGELOG.md` (next to the launcher) has the full change log.
