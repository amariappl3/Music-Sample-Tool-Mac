# Staged for testing: an in-memory disk for opened logins (Mac)

Status: NOT built. Desirable, but it must be tested on a real Mac before it ships.
Origin: review item S-M1 (REVIEW.md), decided on 2026-12-03: keep the FileVault warning for now (option 1).

## The problem

A Mac has no folder that lives only in memory (Linux has $XDG_RUNTIME_DIR). A login opened from a saved
profile is written to the private temp folder ($TMPDIR), which is on disk:

- the yt-dlp copy lasts until the run ends;
- the mpv copy lasts as long as that player stays open (the kept-alive player can run for days);
- a crash leaves the file until the next command's sweep.

Today `cookie_files._warn_disk_not_encrypted()` says so once a day when FileVault is off or cannot be checked.
With FileVault off, the disk (and any backup of it) can hold the full YouTube session in plain text.

## The idea (option 3)

Keep opened logins on a RAM disk that exists only while it is needed:

1. Create the device with `hdiutil attach -nomount ram://<sectors>` (a few MB is plenty), make a file system on
   it (`newfs_hfs` or `diskutil erasevolume`), and mount it on a folder inside the private temp folder, owned by
   the user, 0700, with `nobrowse` so Finder and Spotlight leave it alone.
2. Point `_unlocked_dir()` and `_private_ram_dir()` (Mac branch) at that mount, so opened logins and mpv's
   cookie copy never reach the disk.
3. Detach it (`hdiutil detach`) when the last opened login is deleted, and at reboot it vanishes by itself.

## What has to be tested on a real Mac before building it

- Does `hdiutil attach` + a file system + mount work for a normal (non-admin) account on current macOS?
- Does the mount stay private (owner, 0700, not visible in /Volumes, no Spotlight indexing, no backup)?
- Failure modes: the attach fails, the volume is full, the volume is ejected while mpv is running, a crash with
  the volume still mounted (the next start must find it, sweep it, and detach it).
- The mpv case: the volume must stay up as long as the kept-alive player, and be detached once the player ends.
- Fall back to the current behaviour (temp folder + warning) when any step fails, and say so once.
- Speed: attach + format + mount time added to the first saved-login use.

## Cheaper option held in reserve (option 2)

Refuse to open saved logins while FileVault is off, with a message saying how to turn it on, or to use a plain
cookies file or a browser login. Simple and strict, but it stops saved logins for people without FileVault.
