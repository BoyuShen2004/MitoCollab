# 7. Save, submit, review, and feedback

[User guide](../user-guide.md) · Previous: [Region and assisted tools](06-assisted-and-track.md) · Next: [Collaboration and safety](08-collaboration-and-safety.md)

## Save is not Submit

1. **Save** writes pending browser edits to the mutable working label. The editor
   also attempts autosave; **Verify** flushes pending planes first.
2. **Submit for review** creates an immutable snapshot of the saved draft.
3. A manager decision may promote that snapshot to the official label or
   return the task for more work.

Always save and confirm there are no unsaved changes before submission. A
submission does not implicitly include edits that still exist only in browser
memory.

## Two submission channels

- **In-app submission** snapshots the working draft and can be inspected in the
  browser with **View**.
- **Offline annotation upload** accepts a completed label file through the task
  submission page and records QC information.

A task may have one pending in-app and one pending offline submission. They are
reviewed independently until one is approved. Do not assume uploading a file
replaces the current in-app draft.

Resubmitting supersedes only the older pending submission in that channel;
its history and snapshot file remain. Revision/reject leaves a pending sibling
channel alone, so the task stays **Submitted** while that sibling awaits review.
The editing gate is assignment/manager permission plus an unlocked task, rather
than a fixed list of statuses. Managers can also edit and submit unlocked tasks.
A stale review form for an already decided/voided submission fails; reload the
task and inspect its latest history instead of retrying the old decision.

## Manager review

Review happens on the task's own page, at the end of its timeline — you read the
history and act where it ends. Open the task from Home → **Awaiting review**, or
from the project's **Tasks** tab.

The decision box shows the round, source channel, annotator, notes, QC status,
and any commented instances. For an in-app snapshot, **View this submission**
opens the viewer on the **submitted snapshot** — the exact file that **Approve**
installs as the official label:

- A banner reads *Viewing submission round N (submitted …) – read-only*.
- Labels, the Labels panel, 3-D and *Region only* all read the snapshot. Every
  editing tool, Save, Track and the AI tools are off; the server also refuses
  any write made in this mode.
- Proposed / Edited / Verified are shown as they were at submit. Rounds
  submitted before this was recorded show the current states instead, and the
  banner says so.
- **Open current working version** (in the banner) jumps to the same place in
  the live working draft. The plain **View** in the page header also shows the
  working draft.

The annotator may keep editing after submitting, so the working draft and the
snapshot can differ. Judge the snapshot: it is what your decision acts on. This
is also the only route from which a manager's label comment is saved against the
round being decided.

An older `/submissions/<id>/review` link still works; it redirects onto the
task.

Available decisions are:

| Decision | Result |
| --- | --- |
| Approve & close | Install the snapshot as the official label and lock further painting/submission |
| Approve & keep open | Install the official label but allow another annotation and review round |
| Request revision | Return the reviewed channel for more work; do not change the official mask |
| Reject | Return the reviewed channel; do not change the official mask |

Deciding leaves you on the task: its state pill updates, the timeline gains an
entry, and — if another submission is waiting — **Next waiting submission →**
takes you straight to it. No decision sends you back to a home page.

Approval voids the competing pending channel and starts a fresh working copy
from the official label. A later open round starts a fresh per-label
verification lifecycle. Source images and region masks are never modified.

The **Official label** measurement source follows the volume's current label
reference: initially registered labels, then an installed approved snapshot.
There is also a tested exception: withdrawing working-team assignments can
promote the saved working label without approval. See [assignment withdrawal](03-people-and-assignment.md#working-team-changes-and-withdrawal).

## Comment on a specific instance

While reviewing a submission in the viewer, right-click a labeled mitochondrion
and choose **Comment on label #…**. Enter a focused correction or question. The
comment records the submission round, label ID, and current axis/3-D location.

The manager sees these under **Commented instances** and may delete an erroneous
comment before deciding. The annotator sees feedback under Home → **Feedback**.
Both buttons reopen the task at the recorded view with the label soloed, which
is more precise than describing a location in free text — but they open
different versions:

| Button | Opens | Use it to |
|---|---|---|
| **View** | The commented round's submitted snapshot, read-only | See exactly the object the manager commented on, even if ids were later merged, split or renumbered |
| **Annotate** | The current working draft, editable | Make the correction |

If the commented label id no longer exists in the working draft, or its voxel
count differs from the snapshot by more than 20 %, **Annotate** shows *This
object has changed since round N. Compare with the submitted version.* — the
link opens that round's snapshot at the same place.

Instance comments supplement the overall decision comment. They do not edit the
label and do not by themselves change task status.

## Revision loop

1. Annotator opens the feedback item with **View** to see the object in the
   commented round's snapshot, as the manager saw it.
2. Annotator switches to **Annotate** (the working draft) and corrects it.
3. Save until no unsaved changes remain.
4. Submit a new snapshot through the same intended channel.
5. Manager reviews the new round and records a decision.

[User guide](../user-guide.md) · Previous: [Region and assisted tools](06-assisted-and-track.md) · Next: [Collaboration and safety](08-collaboration-and-safety.md)
