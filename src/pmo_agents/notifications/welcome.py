"""The welcome email a new Ondatrace Lite user gets once they confirm their email address.

Sent once, from the verify-email route, through the same EmailSender as every other notification.
The HTML mirrors the hand-written welcome the owner sent to the first Lite signup (2026-11-28). Images
are hosted on ondatrace.com (img/email/) because Gmail drops inline SVG and data: images.
"""

from __future__ import annotations

SUBJECT = "Welcome to Ondatrace (and thanks for joining the beta)"

TEXT = """Welcome to Ondatrace

Thanks for signing up for Ondatrace Lite. You're one of the very first people to use it, and I'm glad you're here.

Ondatrace gives your Claude a memory for your projects. Claude reads the tools you've connected, saves what matters, and tells you what needs your attention: slipping dates, open risks and decisions that are waiting on someone.

A QUICK NOTE: ONDATRACE IS IN BETA
That means two things. First, your feedback is especially valuable right now. What you tell me shapes what gets built next. Second, you may run into the odd glitch or something that doesn't work the way you'd expect. If you do, please tell me. There are two easy ways:
- Use the "Feedback on this page" box at the bottom of any page in Ondatrace. It tells me exactly where you were.
- Or just reply to this email.
I read every message and fix things quickly.

GETTING STARTED TAKES ABOUT FIVE MINUTES
1. Add Ondatrace to Claude. Sign in to Ondatrace and follow the setup page. It takes a couple of clicks.
2. Connect the tools you already use in Claude, such as Slack, email or your calendar. The more Claude can see, the more useful Ondatrace gets.
3. Ask Claude for your first review, in the same chat where your tools are connected:

"Check my connected tools for my project in Ondatrace. If I don't have a project there yet, suggest one and set it up once I agree. Save what matters to Ondatrace, then review the project and tell me what needs attention."

Open Ondatrace: https://app.ondatrace.com/login

Your Claude does the reading and thinking. Ondatrace only keeps what Claude saves, so you stay in control of what goes in.

If you have ten minutes sometime in the next couple of weeks, I'd love to hear how it's going: what helped, what was confusing, and what you wish it did. Just hit reply.

Thanks again for being one of the first,
Justin Scoville, PMP, PgMP
Founder, Ondatrace

You're getting this because you created an Ondatrace Lite account at ondatrace.com.
(c) 2026 Ondatrace LLC
"""

HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Welcome to Ondatrace</title>
</head>
<body style="margin:0;padding:0;background:#f3f6f5;">
<span style="display:none;max-height:0;overflow:hidden;opacity:0;">You're one of the first people on Ondatrace Lite. Here's how to get started, and why your feedback matters so much right now.</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f3f6f5;">
  <tr>
    <td align="center" style="padding:32px 16px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border:1px solid #d5dfdc;border-radius:12px;">
        <tr>
          <td style="background:#0c2f2c;border-radius:12px 12px 0 0;padding:24px 32px;">
            <span style="font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:22px;font-weight:700;color:#ffffff;letter-spacing:0.2px;"><img src="https://ondatrace.com/img/email/compass-o-light.png" width="21" height="21" alt="O" style="display:inline-block;width:21px;height:21px;border:0;vertical-align:-3px;margin-right:1px;">ndatrace</span>
            <span style="display:inline-block;margin-left:10px;padding:3px 9px;border-radius:999px;background:#17504a;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:11px;font-weight:600;color:#d6ebe7;text-transform:uppercase;letter-spacing:0.8px;vertical-align:3px;">Beta</span>
          </td>
        </tr>
        <tr>
          <td style="padding:32px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:16px;line-height:1.6;color:#12211e;">
            <p style="margin:0 0 16px;font-size:24px;font-weight:700;line-height:1.3;">Welcome to Ondatrace</p>
            <p style="margin:0 0 16px;">Thanks for signing up for Ondatrace Lite. You're one of the very first people to use it, and I'm glad you're here.</p>
            <p style="margin:0 0 24px;">Ondatrace gives your Claude a memory for your projects. Claude reads the tools you've connected, saves what matters, and tells you what needs your attention: slipping dates, open risks and decisions that are waiting on someone.</p>
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 28px;">
              <tr>
                <td style="background:#dcefeb;border-left:4px solid #0f766e;border-radius:8px;padding:18px 20px;">
                  <p style="margin:0 0 8px;font-weight:700;color:#0b5c55;">A quick note: Ondatrace is in beta</p>
                  <p style="margin:0;font-size:15px;color:#12211e;">That means two things. First, your feedback is especially valuable right now. What you tell me shapes what gets built next. Second, you may run into the odd glitch or something that doesn't work the way you'd expect. If you do, please tell me. There are two easy ways:</p>
                  <ul style="margin:10px 0 0;padding-left:20px;font-size:15px;color:#12211e;">
                    <li style="margin:0 0 6px;">Use the <strong>Feedback on this page</strong> box at the bottom of any page in Ondatrace. It tells me exactly where you were.</li>
                    <li style="margin:0;">Or just reply to this email.</li>
                  </ul>
                  <p style="margin:10px 0 0;font-size:15px;color:#12211e;">I read every message and fix things quickly.</p>
                </td>
              </tr>
            </table>

            <p style="margin:0 0 12px;font-size:18px;font-weight:700;">Getting started takes about five minutes</p>
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 20px;">
              <tr>
                <td width="36" valign="top" style="padding:0 0 14px;"><span style="display:inline-block;width:26px;height:26px;line-height:26px;border-radius:50%;background:#0f766e;color:#ffffff;font-size:14px;font-weight:700;text-align:center;">1</span></td>
                <td valign="top" style="padding:2px 0 14px;"><strong>Add Ondatrace to Claude.</strong> Sign in to Ondatrace and follow the setup page. It takes a couple of clicks.</td>
              </tr>
              <tr>
                <td width="36" valign="top" style="padding:0 0 14px;"><span style="display:inline-block;width:26px;height:26px;line-height:26px;border-radius:50%;background:#0f766e;color:#ffffff;font-size:14px;font-weight:700;text-align:center;">2</span></td>
                <td valign="top" style="padding:2px 0 14px;"><strong>Connect the tools you already use in Claude,</strong> such as Slack, email or your calendar. The more Claude can see, the more useful Ondatrace gets.</td>
              </tr>
              <tr>
                <td width="36" valign="top" style="padding:0;"><span style="display:inline-block;width:26px;height:26px;line-height:26px;border-radius:50%;background:#0f766e;color:#ffffff;font-size:14px;font-weight:700;text-align:center;">3</span></td>
                <td valign="top" style="padding:2px 0 0;"><strong>Ask Claude for your first review,</strong> in the same chat where your tools are connected:</td>
              </tr>
            </table>

            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 28px;">
              <tr>
                <td style="background:#f3f6f5;border:1px solid #d5dfdc;border-radius:8px;padding:14px 16px;font-size:15px;color:#12211e;font-style:italic;">"Check my connected tools for my project in Ondatrace. If I don't have a project there yet, suggest one and set it up once I agree. Save what matters to Ondatrace, then review the project and tell me what needs attention."</td>
              </tr>
            </table>
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 28px;">
              <tr>
                <td style="background:#0f766e;border-radius:8px;">
                  <a href="https://app.ondatrace.com/login" style="display:inline-block;padding:13px 26px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:16px;font-weight:600;color:#ffffff;text-decoration:none;">Open Ondatrace</a>
                </td>
              </tr>
            </table>

            <p style="margin:0 0 16px;">Your Claude does the reading and thinking. Ondatrace only keeps what Claude saves, so you stay in control of what goes in.</p>
            <p style="margin:0 0 24px;">If you have ten minutes sometime in the next couple of weeks, I'd love to hear how it's going: what helped, what was confusing, and what you wish it did. Just hit reply.</p>

            <p style="margin:0;">Thanks again for being one of the first,</p>
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:14px 0 0;">
              <tr>
                <td valign="middle" style="padding-right:14px;"><img src="https://ondatrace.com/img/email/compass-o.png" width="44" height="44" alt="Ondatrace" style="display:block;width:44px;height:44px;border:0;"></td>
                <td valign="middle" style="border-left:2px solid #dcefeb;padding-left:14px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;">
                  <p style="margin:0;font-weight:700;font-size:16px;color:#12211e;">Justin Scoville, PMP, PgMP</p>
                  <p style="margin:0;color:#5a6a64;font-size:14px;">Founder, Ondatrace</p>
                </td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td style="border-top:1px solid #d5dfdc;padding:20px 32px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;font-size:12px;line-height:1.5;color:#5a6a64;">
            You're getting this because you created an Ondatrace Lite account at <a href="https://ondatrace.com" style="color:#0b5c55;">ondatrace.com</a>.<br>
            &copy; 2026 Ondatrace LLC
          </td>
        </tr>

      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""


def send_welcome(email_sender, email: str) -> bool:
    """True once the sender accepted the message. Never raises: a missing welcome must not block sign-in."""
    try:
        return email_sender.send([email], SUBJECT, TEXT, html=HTML) is not False
    except Exception:  # noqa: BLE001 - the welcome is a courtesy; the verified account matters more
        return False
