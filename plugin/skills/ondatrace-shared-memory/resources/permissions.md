# Folders and permissions

SharePoint permissions protect the workspace; the skill can't enforce or see them. Menu names are those of SharePoint
in Microsoft 365 and can differ slightly between organizations. If an option is missing, the SharePoint admin may have
turned it off; suggest asking them.

## Layout

```
Ondatrace workspace/            leader only (and backup owner)
  roster.md                     who is in, their folder, projects, status
  portfolio-graph.md            the leader's merged view across projects
  settings.md                   excluded topics, share-up rhythm, leader views
  reports/                      saved portfolio views
  pm-priya-shah/                Priya and the leader
    context-graph.md            Priya's projects, in full
    shared-up.md                items Priya approved for the leader
    notes-from-leader.md        notes the leader leaves for Priya
  pm-sam-ortiz/                 Sam and the leader
    ...
```

| | Leader (and backup) | Each PM | Other PMs | Everyone else |
| --- | --- | --- | --- | --- |
| Workspace folder and its files | Full control | no access | no access | no access |
| That PM's own folder | Full control | Can edit | no access | no access |

What this does and doesn't protect, to say plainly:
- PMs can't see the roster, the portfolio graph or each other's folders.
- The leader **can** open every PM folder. The skill only reads shared-up.md when working for the leader, but that's a
  rule, not a lock. Tell PMs this.
- SharePoint and Microsoft 365 admins can open everything.
- Deleted text stays in version history and the recycle bins for a while.

## Create the site

A new private site used only for this keeps the workspace away from anyone who already has access to an existing site.

1. Open SharePoint (from the Microsoft 365 app launcher, or https://<your-company>.sharepoint.com).
2. Choose **+ Create site**, then **Team site**. If you're offered templates, pick the standard team template.
3. Name it, for example "PMO Ondatrace workspace". Set **Privacy settings** to **Private - only members can access
   this site**.
4. When asked to add members, add only the backup owner (as an owner), or nobody. Don't add the PMs here: they get
   their own folders later, not the site.
5. Open **Documents** on the left. That's where the workspace goes.

If they can't create sites: ask the SharePoint admin for a new private site with only the leader as owner. As a last
resort a folder in the leader's OneDrive works the same way, but it is tied to the leader's account and may be removed
if they leave the organization.

## Lock the workspace folder

1. In Documents, create a folder called "Ondatrace workspace" (or let Claude create it).
2. Hover over the folder, select the circle to the left of its name, then choose **...** (Show actions) and
   **Manage access**.
3. Look at everyone listed. On a new private site with no members it should be only the leader (and backup owner).
4. If anyone else is there (a Members or Visitors group, Everyone, a link): open **Advanced settings** at the bottom of
   Manage access. It opens a permissions page. Choose **Stop Inheriting Permissions**, confirm, then tick the groups or
   people that shouldn't be there and choose **Remove User Permissions**.
5. Back in Manage access, remove any sharing link (Anyone, People in your organization).
6. Read the final list to Claude.

## Give a PM their folder

1. Open the workspace folder and create the PM's folder (or let Claude create it with its three files).
2. Select the PM's folder, choose **...** then **Manage access**.
3. Choose **Grant access** (or **Share**, depending on the version), enter the PM's work email, set the permission to
   **Can edit**, untick "Notify people" if the leader prefers to send their own message, and choose **Grant access**.
4. Check the link type wasn't changed to "Anyone" or "People in your organization": access should be for this person
   only.
5. Read the folder's access list to Claude: leader (and backup) and this PM only.
6. Open Manage access on the workspace folder once more and confirm the PM is not listed there.

The PM can now open their own folder through the link but can't browse up into the workspace folder.

## Remove a PM

1. Select the PM's folder, **...**, **Manage access**.
2. Next to the PM's name, open the permission menu and choose **Remove access** (or **Stop sharing**).
3. Read the list back to Claude.

## Checking a person's access

On the permissions page (Manage access, then **Advanced settings**) choose **Check Permissions** and enter a name. It
shows what that person can do on that folder. Useful when a PM says they can't open their folder, or can see too much.

## Keeping it safe

- **Monthly:** open Manage access on the workspace folder and each PM folder and compare with the table. Look for new
  links, guests and groups.
- **Something sensitive was written:** remove it from the file, then open the file's **Version history** and delete the
  older versions that contain it, and empty the site's recycle bin and its second-stage recycle bin. Retention
  policies may still keep a copy; tell IT. Add the topic to the excluded list in settings.md.
- **Someone leaves:** remove their access the same day (walkthrough D). Copies they downloaded can't be taken back.
