# Unreleased (after 14.4.4): background warnings

Not yet given a version number.

- Warnings from background downloads are no longer thrown away. A short note goes in the job's report (`download --status`, the Downloads page), and the full text in the job's log.
- `download --log JOB` shows a job's log. Logs and job reports are deleted or hidden 48 hours after they were written; your own saved notes are not affected.
- Show logs (Downloads page) opens a pop-out window: one job (newest by default) or All jobs; Live updates; Copy to clipboard only.
- Logs are private (0600), links are never followed, control codes are removed and the AcoustID key is hidden.

Still open (not part of this change): the Mac copy is not yet updated; a warning printed by code that is not routed through the job notes is still discarded in a background job.
