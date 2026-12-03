"""A small labeled set of realistic work signals for measuring the Work Signal Agent.

Four real pieces of work, each seen the way a design partner's inbox actually shows it -- rarely as a
tidy "please start a project" request, mostly as status updates, blockers, date risks and decision
requests about work nobody has modeled yet -- plus everyday noise that should NOT become work.

`work` is the initiative a message belongs to, or None for noise. Used by
tests/test_work_signal_recall_live_api.py (real model, excluded by default).
"""

from __future__ import annotations

CORPUS = [
    # Ledger Move -- a billing-platform migration already underway, never set up in Ondatrace.
    {"work": "ledger_move", "source": "email", "author": "Dana Reyes", "body": (
        "Quick heads-up on the billing cutover: the vendor still hasn't sent the new billing schema. "
        "If we don't have it by Oct 10 we can't hit the Nov 1 go-live for the Ledger Move. Can we get a "
        "decision on whether to push the date?")},
    {"work": "ledger_move", "source": "chat", "author": "Priya Shah", "body": (
        "ledger move standup: data mapping is done. load test env is still not provisioned, infra says "
        "maybe 2 more weeks. I'll send finance the revised migration plan Friday.")},
    {"work": "ledger_move", "source": "email", "author": "Finance Ops", "body": (
        "Re: billing migration -- finance needs two weeks of parallel run on the new billing system "
        "before we switch off the old one. Please factor that into the cutover plan.")},
    {"work": "ledger_move", "source": "meeting_transcript", "author": "Sam Ortiz", "body": (
        "Sam: where are we on the billing migration? Dana: schema is the long pole, everything else is "
        "on track. Sam: okay, let's review the go-live date next Tuesday.")},

    # Beacon -- a mobile app launch.
    {"work": "beacon", "source": "email", "author": "Marketing", "body": (
        "Beacon launch: app store screenshots and the press kit need final copy by Oct 20 so we can "
        "submit for review ahead of the Nov 15 launch.")},
    {"work": "beacon", "source": "chat", "author": "Lee Park", "body": (
        "beacon ios build 0.9 is in testflight. android is blocked on the push notification SDK "
        "upgrade, should be unblocked tomorrow.")},
    {"work": "beacon", "source": "meeting_transcript", "author": "Sam Ortiz", "body": (
        "Sam: For the mobile launch (Beacon) we need the same two backend engineers who are on the "
        "billing migration in October. Dana: that's going to be a problem, they're fully booked until "
        "that go-live.")},

    # Vendor consolidation -- a new request.
    {"work": "vendor_consolidation", "source": "email", "author": "CFO Office", "body": (
        "We're paying for three separate observability vendors. I'd like a small team to evaluate "
        "consolidating onto one by end of Q1 -- please propose an owner and a plan.")},
    {"work": "vendor_consolidation", "source": "chat", "author": "Ravi Iyer", "body": (
        "started pulling contract end dates for the observability vendors for the consolidation "
        "review. datadog renews in feb so that's our real deadline.")},

    # SOC 2 -- a compliance effort with an external deadline.
    {"work": "soc2", "source": "email", "author": "Security", "body": (
        "SOC 2 Type II: the auditor wants evidence for access reviews and change management by Dec 1. "
        "We still don't have an owner for change-management evidence.")},
    {"work": "soc2", "source": "chat", "author": "Ana Lopez", "body": (
        "soc2 update - access review evidence is collected for q3. q4 review is scheduled for dec 5 "
        "which is after the auditor deadline, flagging.")},

    # Noise -- should not become work.
    {"work": None, "source": "email", "author": "Office", "body": (
        "Reminder: the kitchen will be cleaned on Friday afternoon, please take your food home.")},
    {"work": None, "source": "chat", "author": "Lee Park", "body": "lunch anyone? thinking tacos at 12:30"},
    {"work": None, "source": "email", "author": "IT", "body": (
        "Your password will expire in 7 days. Please update it from the self-service portal.")},
    {"work": None, "source": "chat", "author": "Priya Shah", "body": (
        "can someone share the link to the holiday calendar? thanks!")},
    {"work": None, "source": "email", "author": "HR", "body": (
        "Open enrollment for benefits starts next Monday and runs for two weeks.")},
]
