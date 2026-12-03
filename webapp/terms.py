"""Ondatrace terms of service and their version.

Shown and accepted at /terms. Changing TERMS_VERSION asks every user to review and accept again at
their next sign-in. docs/legal/README.md lists what still needs a lawyer's review.
"""

from __future__ import annotations

TERMS_VERSION = "2026-11-16-claude"
TERMS_DATE = "November 16, 2026"
TERMS_TITLE = "Ondatrace terms of service"

# (heading, blocks): a block is a paragraph string, or a list of bullet strings.
TERMS_SECTIONS: list[tuple[str, list]] = [
    ("Who we are", [
        "Ondatrace is provided by Ondatrace LLC, Utah, USA (\"we\"). These terms apply to the Ondatrace "
        "app at app.ondatrace.com and to every team that uses it. Template purchases from ondatrace.com "
        "have their own terms of sale.",
        "\"You\" means the person using Ondatrace and the organization that set up the team. If you "
        "accept these terms for an organization, you confirm that you can.",
    ]),
    ("Your account and team", [
        [
            "Keep your sign-in details private and tell us straight away if you think someone else used "
            "your account.",
            "A team's Owner decides who joins and what each member can see.",
            "Use Ondatrace only for your organization's own work.",
        ],
    ]),
    ("Plans, trials and payment", [
        "The free plan is for one person and one project. No card is needed and you will not be charged "
        "unless you choose a paid plan. It works through your own Claude, so it works best with a paid "
        "Claude plan, and a free Claude plan has tighter usage limits. We can change the free plan's "
        "limits with notice.",
        "Solo is priced per person per month. Team and PMO plans are priced per team per month, flat, up to the "
        "number of people on the plan. Prices are listed at ondatrace.com and are in US dollars, without tax.",
        "If you sign up for a paid plan with a free trial, you add a card at the start. The first charge happens "
        "when the trial ends unless you cancel before then. After that, your plan renews every month "
        "until you cancel.",
        "Stripe takes payment for us. The team's Owner can update the card or cancel from Settings. "
        "A cancellation takes effect at the end of the "
        "current billing period. We don't refund part months, except where the law requires it.",
        "We'll give you at least 30 days' notice by email before a price change applies to you.",
    ]),
    ("Your data", [
        "You own the information you add or that your Claude saves for you (\"your data\"). You give us "
        "permission to use it only to run Ondatrace for you, to keep it secure and to fix problems.",
        [
            "Ask your Claude to save only what you're allowed to share with Ondatrace.",
            "Check what it saved on your project page and delete anything you did not mean to share.",
            "Do not upload passwords, API secrets, payment card data, protected health information, "
            "export-controlled data or other regulated or highly sensitive information.",
            "If your organization needs a data processing agreement, email us and we'll provide one.",
        ],
        "To understand how Ondatrace is used, we record the page path and time of signed-in page views "
        "and link those records to your account and, where applicable, your team. We use summaries of "
        "this activity to improve the product. Select Stop sharing usage data in the app footer to stop "
        "new page-view records. This does not delete past records or turn off records needed for "
        "security, billing, support or service operations.",
        "Authorized Ondatrace staff can see account and membership information and usage summaries in "
        "the operator dashboard. The dashboard does not give staff routine access to your team's "
        "projects or saved content. Staff may access data when needed to operate or secure "
        "Ondatrace, investigate a problem or respond to a support request, subject to the privacy notice.",
        "We may invite early beta users to share feedback. Giving feedback is optional. We don't "
        "sell your data, and we don't use it to train general AI models.",
    ]),
    ("Your Claude, your tools and service providers", [
        "You connect your tools in your own Claude, not in Ondatrace. Ondatrace does not sign in to your "
        "tools or read them. Your Claude reads them and saves to Ondatrace only what you ask it to.",
        "Ondatrace does not send your content to an AI model provider. When you use Claude with Ondatrace, "
        "your own Claude account and Anthropic's terms apply to what Claude reads and does. We are not "
        "responsible for Claude's availability or for what it gets right or wrong.",
        "To run Ondatrace we use service providers that process data for us. Our host stores the database, "
        "and our email and error-monitoring services receive limited details. The privacy notice lists "
        "them all.",
    ]),
    ("What the AI does and doesn't do", [
        [
            "The findings, summaries, risks and suggestions in Ondatrace are written by your Claude. "
            "AI-generated findings can be incomplete or wrong. "
            "Ondatrace supports your decisions and isn't an authoritative source.",
            "You stay responsible for project, customer, people, financial, legal, security and "
            "operational decisions. Check the evidence before acting on a finding.",
            "Ondatrace doesn't make consequential changes in your tools or send messages without a "
            "person's approval.",
            "Don't use Ondatrace as the only system of record for business-critical information.",
        ],
    ]),
    ("Acceptable use", [
        [
            "Don't try to get into another team's data, test our security without written permission, "
            "or overload the service.",
            "Don't use Ondatrace to break the law or anyone's rights, or to build a competing product.",
            "Don't resell access to Ondatrace.",
        ],
        "We may suspend an account or team that breaks these rules. We'll tell you why unless the law or "
        "a security risk prevents it.",
    ]),
    ("Availability and changes", [
        "We work to keep Ondatrace available and secure, but we don't promise it will be uninterrupted "
        "or error-free. We may change or improve features. If we remove something you pay for, we'll "
        "tell you first.",
    ]),
    ("Ending your use", [
        "You can cancel at any time. We may end these terms with 30 days' notice, or straight away if "
        "you seriously break them.",
        "When a team's subscription ends, its Owner can ask for an export of its data for 30 days. "
        "After that we delete it, apart from records the law requires us to keep and copies in backups "
        "that expire on their normal schedule.",
    ]),
    ("Liability", [
        "Apart from what the law doesn't let us exclude, Ondatrace is provided as it is, and our total "
        "liability for any claim is limited to what your team paid us in the 12 months before it. We "
        "aren't liable for indirect losses such as lost profits, lost data or lost business.",
    ]),
    ("The law that applies", [
        "These terms are governed by the laws of the State of Utah, USA.",
    ]),
    ("Changes to these terms", [
        "If we change these terms in a way that matters, we'll ask you to accept the new version the "
        "next time you sign in. Questions: ondatrace@ondatrace.com.",
    ]),
]


def _plain(sections) -> str:
    lines = [TERMS_TITLE.upper(), ""]
    for heading, blocks in sections:
        lines += [heading, ""]
        for block in blocks:
            lines += ([f"- {item}" for item in block] if isinstance(block, list) else [block])
            lines.append("")
    lines.append(f"These terms are dated {TERMS_DATE}.")
    return "\n".join(lines)


# The plain text (scripts/pilot_preflight.py checks it carries the required warnings).
TERMS_TEXT = _plain(TERMS_SECTIONS)


def terms_sections() -> dict:
    return {"title": TERMS_TITLE, "date": TERMS_DATE, "sections": TERMS_SECTIONS}
