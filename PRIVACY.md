# Privacy Policy

**Music Sample Tool** (the command-line tool and its window, "the tool")
Effective date: 10 December 2026 · Applies to version 15.4.0 and later

## 1. The short version

- The tool runs **only on your own computer**. There is no account with us, no server of ours, and no
  analytics, telemetry, advertising or crash reporting of any kind.
- **We never receive your data.** Everything the tool reads or saves stays on your computer, except what it
  sends, at your request, directly to the online services you choose to use with it.
- Sign-in tokens are kept in your operating system's **keyring**, never in a plain file and never in logs.
- You can remove everything the tool keeps by signing out and deleting the folders listed in section 4.

## 2. Who is responsible

The tool is open-source software that you install and run yourself. The person or organisation that
publishes this copy ("we") is the developer, but we do not operate any service that collects your
information. You can reach us here:

- **Email:** apitools4@gmail.com
- **Mailing address:** 119 S Western Ave, Unit 1 #803, Chicago, IL 60612, United States

## 3. What the tool connects to, and only when you ask

The tool contacts other services only to do something you asked for. Each of these services has its own
privacy policy and terms, which apply to what you send to them.

| When you… | The tool connects to | What is sent |
|---|---|---|
| search, play or download music | the online music service the tool works with | your search words and the items you choose; if you choose to sign in, your login cookies for that service |
| turn on the optional track check (only with your own key) | AcoustID (acoustid.org) | an audio **fingerprint** and your key; never the audio file itself |
| upload files to cloud storage (section 6) | your cloud-storage provider's sign-in and file servers | the files you chose and your sign-in token |
| check for or install an update | the tool's public code repository on GitHub | an ordinary request for the latest version |

Nothing else leaves your computer. The tool does not sell, rent, share or transfer your information to
anyone, and we never see it.

## 4. What is kept on your computer

| What | Where | Protection | How long |
|---|---|---|---|
| Your music library, queue and download index | your library folder (inside `~/Music` unless you chose another) | your normal file permissions | until you delete it |
| Settings, notes and saved login profiles | `~/.config/ytmusic-cli/` | private to your user account; saved login profiles are encrypted | until you delete them |
| Sign-in tokens (cloud storage) and saved logins | your operating system's keyring | encrypted by the keyring; never written to a file | until you sign out |
| Job reports and warning logs | a private state folder for your user account | private to your user account; secrets are removed before anything is written | 48 hours |
| Temporary files while playing or downloading | your private runtime folder | private to your user account | deleted when the task ends |

Logs, reports, status screens and trace output are filtered so that **tokens, passwords, cookies and
client secrets are never written to them**. The tool's test suite plants fake secrets and checks every output
for them.

## 5. Your choices

- **Use it without signing in.** Searching and playing work without any login.
- **Sign out at any time.** Signing out of cloud storage asks the provider to cancel the tool's access and
  deletes the token from your keyring (section 7.5).
- **Delete your data.** Remove the folders in section 4. Nothing about you remains anywhere else on our side,
  because nothing was ever sent to us.

## 6. Scope of the upload feature

The upload feature copies audio files **from your computer to your own cloud-storage account**. It is
deliberately narrow:

- **One direction only.** It uploads. It does not download from, browse, sync, share or delete anything in
  your cloud storage.
- **Only files the tool created.** It asks for the narrowest permission available: access to files *this
  tool* uploads. It **cannot see, open, list or change any other file** in your cloud storage. If a wider
  permission is ever granted, the tool refuses the sign-in, cancels it and saves nothing.
- **Only the files you choose**, and only audio: `.m4a`, `.mp3`, `.opus`, `.flac` and `.wav`, checked by
  their contents, not just their names. A file only *named* like audio is refused.
- **Never your private files.** Settings, keyrings, SSH and GPG keys, browser profiles, system folders, hidden
  files, links and the tool's own folders are always refused, even if you allow files outside your library.
- **Limits.** At most 2 GiB per file, and 1,000 files or 20 GiB per upload. A job over a limit is refused
  as a whole, before anything is sent.
- **You confirm first.** The tool lists exactly what it will send and asks before uploading.
- **Nothing is deleted for good.** Replacing an earlier upload moves it to your cloud storage's own trash.
  Replacing a local original moves it to your desktop Trash, and keeps it if that is not possible.

## 7. Google user data (required disclosure for Google API verification)

This section applies only if you use the upload feature with a Google account.

1. **Data accessed.** With the permission `https://www.googleapis.com/auth/drive.file`, the tool can access
   only the Google Drive files and folders it creates or uploads itself. It also reads the **email address**
   of the signed-in account, only to show you which account is connected.
2. **How it is used.** Only to upload the files you choose, check that each upload arrived intact (by size
   and checksum), find the destination folder, and, if you ask, move an earlier copy that the tool uploaded
   to the trash. The email address is displayed to you and used for nothing else.
3. **Storage.** The access and refresh tokens, the granted permission and the account email address are
   stored only in your operating system's keyring on your computer. They are never sent to us, never written
   to a file or log, and never passed to other programs.
4. **Sharing.** Google user data is not shared with, transferred to or sold to anyone. It travels only
   between your computer and Google.
5. **Retention and deletion.** The data stays in your keyring until you run `./ytmusic gdrive logout` (or
   *Sign out of Drive* on the Logins page). That asks Google to revoke the token and then deletes it from your
   keyring. You can also revoke access at any time from your Google Account's security settings, under
   third-party access.
6. **Limited Use.** The tool's use and transfer of information received from Google APIs adheres to the
   [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
   including the Limited Use requirements. Google user data is not used for advertising, is not read by
   people, and is not used to develop, improve or train generalised artificial-intelligence or
   machine-learning models.

## 8. Security

Tokens are kept in the keyring and the sign-in uses PKCE and a one-time state value. The sign-in page
returns only to your own computer, on a random local port. The tool talks only to fixed HTTPS addresses and
follows no redirects. It refuses to run as the administrator (root) user, and refuses to start if another
account could change its code. No method is perfectly secure; keep your computer and keyring locked.

## 9. Children

The tool is not directed at children under 13 (or the minimum age in your country) and does not knowingly
process their information.

## 10. Changes

Changes to this policy are recorded in this file and in `CHANGELOG.md`, with a new effective date. A change
that widens what the tool accesses will be announced before it takes effect.

## 11. Contact

Questions about this policy, or requests about your data:

- **Email:** apitools4@gmail.com
- **Mailing address:** 119 S Western Ave, Unit 1 #803, Chicago, IL 60612, United States
