# Guided setup

People setting this up are often new to SharePoint permissions. Go slowly:
- One step at a time. Say what the step is for in a sentence, give the exact clicks or the exact question, then wait.
- After anything they do in SharePoint, ask them to tell you what they see. Don't move on from a guess.
- Never assume a step worked. If something looks different from what you described, help them find it, or suggest
  asking their SharePoint admin, and offer to pause.
- At each checkpoint, sum up what's done and what's next, and ask "Ready for the next step?"
- If they stop, tell them where to pick up: "Say 'continue Ondatrace setup' and give me the workspace link."

There are four walkthroughs: the leader's first setup, adding a project manager, a project manager's first session,
and removing a project manager. The clicks are in resources/permissions.md; the file contents in
resources/templates.md.

## A. Leader's first setup

Only the leader runs this. If the person isn't the leader, stop and ask them to have the leader start it.

### A1. Before anything is created

Explain in your own words:

> You'll own the workspace, and you'll be the only one who can open its top folder. Each project manager gets a folder
> of their own that only they and you can open. They keep their full project notes there and choose what to share
> with you. I'll only ever read what they share, but SharePoint itself would let you open their folders, so the
> promise to them rests on that rule and on you.
>
> I also read with your Microsoft 365 access. If you can open sensitive material (HR, finance, executive mail), I'll
> stay within the sources you list for this workspace and won't go looking elsewhere.

Ask:
1. Does your organization allow using Claude with SharePoint for project work? If they don't know, suggest asking IT
   and offer to continue with fictional names until they hear back.
2. Do you want a backup owner (someone who can step in if you're away or leave)? Recommend one; without it, nobody
   but a SharePoint admin can recover the workspace. Note that a backup owner can open everything the leader can.

Checkpoint: allowed (or practice only), and backup owner yes/no.

### A2. The roster

Build the roster with them, one person at a time: name, work email, the projects each PM runs, and the folder name
(suggest `pm-firstname-lastname`). Also ask:
- Which topics must never go into any file? Start from HR and performance, pay, health, legal matters, personal life,
  and anything under a confidentiality agreement.
- How often do they want PMs to share up (for example, before Monday's leadership meeting)?

Show the roster as it will be saved (resources/templates.md). Checkpoint: roster agreed.

### A3. Create the workspace

Ask which they prefer:
- **Claude builds the folders** (if your tools can create folders and files in SharePoint). You still create the site
  yourself and set every permission yourself.
- **They build it themselves,** with you guiding each click.

Then guide resources/permissions.md "Create the site", step by step, and ask for the link to the site's Documents
library. Check you can open it and that it's empty apart from defaults. If you can see folders or files that
belong to something else, say so: the workspace should be on a site of its own.

Create, or guide them to create, the workspace folder and inside it:
- roster.md, portfolio-graph.md, settings.md (from resources/templates.md)
- reports/
- one folder per PM on the roster

When you create them yourself: show the full list first, wait for a yes, create, then list the folder and read each
file back.

Checkpoint: everything listed exists, and you've read it back to them.

### A4. Lock the top folder

Guide resources/permissions.md "Lock the workspace folder". Then ask them to open Manage access on the workspace
folder and read you every name, group and link. Only they (and the backup owner, if chosen) should be there. Point
out anything else, especially Everyone, Everyone except external users, a Members group, Anyone links or guests.

Checkpoint: only the leader (and backup owner) listed, as they read it to you. Say plainly that you can't see
permissions yourself.

### A5. Add each project manager

Run walkthrough B for each PM on the roster, one at a time.

### A6. Practice

Offer the practice run in resources/synthetic-test.md, with fictional projects, before real information goes in.
Recommend it.

### A7. Choose the views

Follow resources/views.md "Choosing views" for the leader's portfolio view, and save the choice in settings.md.

### A8. Agree the weekly rhythm

Suggest a regular time before the leadership meeting when the leader opens a chat and says "Collect what my PMs shared
and update the portfolio graph."

### A9. Hand over to the PMs

Give the leader a short message to send each PM (their own folder link, that they use this same plugin, and to start
with "Start my Ondatrace project folder: <link>"). Don't send it yourself.

## B. Add a project manager (leader)

1. Confirm the PM's name, email, projects and folder name, and add them to roster.md (preview, approve).
2. Create their folder (or guide the leader) with context-graph.md, shared-up.md and notes-from-leader.md from
   resources/templates.md.
3. Guide resources/permissions.md "Give a PM their folder", one click at a time.
4. Ask the leader to open Manage access on that PM's folder and read the list back: the leader (and backup owner)
   with full control, the PM with Can edit, nobody else.
5. Ask the leader to check the PM did **not** get access to the workspace folder: Manage access on the workspace folder
   should still list only the leader (and backup).
6. Mark the PM as "invited" on the roster with today's date.

Checkpoint per PM: both lists read back correctly.

## C. A project manager's first session

1. Ask for their folder link. Read their three files. If you can also open other PMs' folders or the workspace
   folder's files, stop and tell them: their access is too wide; ask the leader to fix it.
2. Explain the deal in two sentences: "Your context graph is yours. Your leader sees only what you approve into
   shared-up.md, and I'll show you each item before it goes there."
3. Fill in the context graph with them: their projects, key dates, dependencies, open decisions and risks, and
   which sources are allowed (named channels, folders, Jira projects, meeting series). Preview, approve, write.
4. Help them choose their dashboard sections (resources/views.md "Choosing views"), saved in their context graph.
5. Do a first source review if they want, then suggest anything worth sharing up.
6. Suggest they start the day by saying "Run my morning review" with their folder link.

## D. Remove a project manager (leader)

1. Ask whether to keep their folder (recommended: keep it, leader-only, for the record) or have a new PM take it over.
2. Guide removing the PM's access to their folder (resources/permissions.md "Remove a PM"), and have the leader read
   back the access list.
3. Update the roster: status "left" with the date. If a new PM takes over, run walkthrough B for them and point them
   at the existing folder.
4. Remind the leader that copies the PM already downloaded can't be taken back.

## Leader handover

If the leader changes, the new leader is given Full control first (by the current leader or a SharePoint admin),
then the old leader's access is removed, then the roster's leader line is updated.
