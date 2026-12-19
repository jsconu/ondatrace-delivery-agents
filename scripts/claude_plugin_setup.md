# Getting started

Everyone (the leader and each project manager) uses this same plugin in their own Claude.

1. Connect your organization's approved Microsoft 365 connector. Saving to SharePoint needs write tools turned on by
   your admin; without them, Claude gives you the text to paste in yourself. Don't widen anyone's access just to make
   the skill work.
2. Start a new chat:
   - **Leader:** "Set up Ondatrace shared memory for my PMO." Claude walks you through the roster, the SharePoint site,
     the folders (Claude can create them, or you can), the permissions, a practice run and your portfolio view.
   - **Project manager:** "Start my Ondatrace project folder: <the link your leader sent>." Claude checks your access,
     builds your context graph with you and sets up your dashboard.

Don't use real company information until your organization's AI and data policies allow this. Your AI provider and
storage provider process the data; the skill sends nothing to Ondatrace.

## Good to know

- The skill works only when someone asks. There are no alerts or live dashboards, and views are snapshots.
- The leader can technically open every PM folder. The skill reads only what PMs share, but that's a rule, not a lock.
- It's built for SharePoint. Do the practice run (resources/synthetic-test.md) in your own site before real
  information goes in. Other storage is untested.
- Claude drafts messages and meetings; people send them. The skill doesn't write to Jira, Slack or other tools.
- Coaching and industry news are available on request (resources/agents/guidance.md). Industry news uses Claude's web
  search.

## Claude help

- https://support.claude.com/en/articles/12542951-set-up-the-microsoft-365-connector
- https://support.claude.com/en/articles/15183774-connect-to-microsoft-365

License: AGPL-3.0; see LICENSE.
