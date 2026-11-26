# Unreleased (after 14.4.2): review round 4

Not yet given a version number.

- A dropped connection, a certificate error or YouTube limiting requests is now reported as a network problem, not as a sign-in problem, so you are no longer offered a login you do not need. If such an error also mentions a sign-in word, a one-line note says which word was ignored.
- The sign-in advice after a failed playback no longer fires on words like "message" or "page".
- The protection against the mpv CVE-2026-123095 trick now checks every field of yt-dlp's answer, and refuses an answer it cannot read instead of letting it through. A refused answer is never saved or reused.
- The code carries far fewer comments. The long explanations at the top of each file moved to the beginner guide, YTMusic_CLI_Beginner_Guide.docx.

Still open: a refused answer is not yet explained on screen (it is in mpv's log), and two sign-in edge cases (a locked keyring on Linux, a slow Keychain on a Mac) are still to fix.
