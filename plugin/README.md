# Ondatrace Delivery Agents

Delivery Agents give a PMO one shared project memory, kept in SharePoint folders you own. Each project manager keeps a private record of their projects and approves what goes up to the leader. Claude compares the plans, tickets, messages and notes you point it to, and shows you where they disagree.

For example, a plan says a feature ships on the 14th, but its ticket moved to a sprint that ends on the 22nd. The project manager sees both dates and where each one came from.

It's made for a PMO leader and their project managers. Everyone uses this same plugin in their own Claude.

## Try it

1. **Set up the workspace (leader).** "Set up Ondatrace shared memory for my PMO." Claude walks you through the roster, the folders and the permissions, one step at a time.
2. **Start your folder (project manager).** "Start my Ondatrace project folder: [the link your leader sent]."
3. **Review your sources.** "Update my context graph from this week's Atlas status meeting and the #atlas channel."
4. **Share up.** "What should I share with my leader this week?" You approve each item, word for word, before it's saved.
5. **See the portfolio (leader).** "Collect what my PMs shared and show me the portfolio view."

Start with the practice run. It uses fictional projects and checks that your folder permissions work before any real information goes in.

## What you need

- A Claude plan that allows skills, and permission from your organization to use one.
- A SharePoint site for the workspace, and the Microsoft 365 connector. Saving files needs the connector's write tools, which an administrator may have to turn on. Without them, Claude gives you the text to paste in.

## What it reads, writes and searches

The plugin is one skill made of written instructions, plus an HTML page Claude fills in when you ask for a dashboard. It installs nothing and has no hooks, server or background jobs.

- **Reads** the workspace folders and the sources you list, through connectors you've already set up. When it works for the leader, its instructions tell it to read only what project managers have shared.
- **Writes** Markdown files in the workspace: the roster, settings, each project manager's record and shared items, the leader's portfolio record and notes. It can create those folders if you ask. Claude shows you a change before saving it. The exception is a direct instruction about your own private file, such as "delay A-4 until Friday", which it saves and then confirms.
- **Shares with your leader, only when you say yes.** An approved item is saved in a file your leader can read.
- **Dashboards** open in the chat. Edits you make there are kept in your browser or Claude's personal artifact storage until you copy them back to Claude. The page makes no network connections.
- **Searches the web, only if you ask for industry news.** Its instructions tell it to leave internal project and customer names out of searches.

It works only when you ask. It doesn't schedule anything, send messages or email, edit tickets, delete files, make payments or change who can open a folder. You set the folder permissions yourself, with Claude explaining each click.

## Before you use real work information

SharePoint's permissions are the only lock. The leader can open every project manager's folder, and SharePoint administrators can open everything. The skill's rules about what to read guide Claude, but they aren't a security boundary. Check your organization's AI and data policies before you start.

This is an early release. Run the practice steps in your own SharePoint site first, and keep using your normal project tools as the record of the work.

Nothing goes to Ondatrace. See [PRIVACY.md](PRIVACY.md) for what is stored, where, and how to delete it.

## If something goes wrong

- **Claude can't save to SharePoint.** The connector's write tools may be off. Ask your administrator, or paste in the text Claude gives you.
- **A project manager can't open their folder.** Ask the leader to open Manage access on that folder and check the name is listed with Can edit.
- **Someone can see too much.** Stop, then ask Claude to "check the folder permissions with me".
- **The dashboard looks out of date.** It's a snapshot. Ask for a new one.

For help or to report a security problem, email ondatrace@ondatrace.com. You can also [open an issue](https://github.com/jsconu/ondatrace-delivery-agents/issues) for anything that isn't sensitive. Please leave out real names, customers and work data.

## License

Free and open source under the [GNU Affero General Public License v3.0](LICENSE). The [Delivery Agents repository](https://github.com/jsconu/ondatrace-delivery-agents) also has a server version you can run yourself.
