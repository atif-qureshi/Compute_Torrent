"""SMTP email delivery helpers for ComputeTorrent account verification and password resets."""

from email.message import EmailMessage
from html import escape
import os
import smtplib
import ssl
from typing import Optional


def _log_link(kind: str, to_email: str, url: str) -> None:
    """Write a link with a secret token to the log only when the operator asks for it."""
    if os.getenv("COMPUTETORRENT_LOG_AUTH_LINKS", "").strip().lower() in {"1", "true", "yes"}:
        print(f"[INFO] SMTP disabled — {kind} link for {to_email}: {url}")
    else:
        print(f"[INFO] SMTP disabled — no {kind} email was sent")


def smtp_settings() -> dict:
    host = os.getenv("SMTP_HOST", "").strip()
    raw_port = os.getenv("SMTP_PORT", "587").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 587
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASS", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip() or user
    use_ssl = os.getenv("SMTP_USE_SSL", "false").strip().lower() in {"1", "true", "yes"}
    use_tls = os.getenv("SMTP_USE_TLS", "true").strip().lower() not in {"0", "false", "no"}
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
        "use_ssl": use_ssl or port == 465,
        "use_tls": use_tls and not (use_ssl or port == 465),
    }


def is_smtp_configured() -> bool:
    cfg = smtp_settings()
    return bool(cfg["host"] and cfg["sender"])


def send_email(to_email: str, subject: str, text_body: str, html_body: str) -> dict:
    """Send an email over configured SMTP. Never raises; returns delivery status dict."""
    cfg = smtp_settings()
    if not cfg["host"] or not cfg["sender"]:
        return {"sent": False, "mode": "disabled", "error": "SMTP is not configured on this server"}

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["sender"]
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        context = ssl.create_default_context()
        if cfg["use_ssl"]:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=15, context=context) as server:
                if cfg["user"] and cfg["password"]:
                    server.login(cfg["user"], cfg["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
                server.ehlo()
                if cfg["use_tls"]:
                    server.starttls(context=context)
                    server.ehlo()
                if cfg["user"] and cfg["password"]:
                    server.login(cfg["user"], cfg["password"])
                server.send_message(msg)
        return {"sent": True, "mode": "smtp", "error": None}
    except Exception as exc:
        print(f"[WARN] SMTP email send failed to {to_email}: {exc}")
        return {"sent": False, "mode": "smtp_error", "error": str(exc)[:220]}


def _wrap_html(title: str, intro: str, cta_label: str, cta_url: str, footer_note: str) -> str:
    safe_title = escape(title)
    safe_intro = escape(intro)
    safe_cta = escape(cta_label)
    safe_url = escape(cta_url, quote=True)
    safe_footer = escape(footer_note)
    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#0c1522;color:#e9edf5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:540px;margin:0 auto;background:#142031;border:1px solid #283a51;border-radius:12px;overflow:hidden;">
    <tr>
      <td style="padding:28px 30px;border-bottom:1px solid #283a51;">
        <div style="font-size:12px;letter-spacing:1.4px;text-transform:uppercase;color:#85b4f7;font-weight:700;">ComputeTorrent</div>
        <h1 style="margin:8px 0 0;font-size:22px;color:#ffffff;">{safe_title}</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:26px 30px;font-size:14px;line-height:1.7;color:#c9d2e3;">
        <p style="margin:0 0 22px;">{safe_intro}</p>
        <p style="margin:0 0 24px;">
          <a href="{safe_url}" style="display:inline-block;padding:12px 22px;background:#2c6fd6;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:600;font-size:14px;">{safe_cta}</a>
        </p>
        <p style="margin:0 0 8px;font-size:12px;color:#9fb0c5;">Or copy and paste this link into your browser:</p>
        <p style="margin:0;font-size:12px;word-break:break-all;color:#85b4f7;">{safe_url}</p>
      </td>
    </tr>
    <tr>
      <td style="padding:18px 30px;background:#0f1a2a;border-top:1px solid #283a51;font-size:12px;color:#9fb0c5;">
        {safe_footer}
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_verification_email(to_email: str, user_name: str, verify_url: str) -> dict:
    subject = "Verify your ComputeTorrent email address"
    text_body = (
        f"Hi {user_name},\n\n"
        "Please verify your email address for your ComputeTorrent workspace by opening the link below:\n\n"
        f"{verify_url}\n\n"
        "This link expires in 24 hours. If you did not create a ComputeTorrent account, you can ignore this email.\n"
    )
    html_body = _wrap_html(
        title="Verify your email address",
        intro=f"Hi {user_name}, confirm your email address to verify your isolated ComputeTorrent workspace account.",
        cta_label="Verify Email Address",
        cta_url=verify_url,
        footer_note="This verification link expires in 24 hours. If you did not sign up for ComputeTorrent, you can safely ignore this message.",
    )
    result = send_email(to_email, subject, text_body, html_body)
    if result["mode"] == "disabled":
        _log_link("verification", to_email, verify_url)
    return result


def send_password_reset_email(to_email: str, user_name: str, reset_url: str) -> dict:
    subject = "Reset your ComputeTorrent password"
    text_body = (
        f"Hi {user_name},\n\n"
        "We received a request to reset your ComputeTorrent workspace password. Use the link below within 30 minutes:\n\n"
        f"{reset_url}\n\n"
        "If you did not request a password reset, you can safely ignore this email — your password will remain unchanged.\n"
    )
    html_body = _wrap_html(
        title="Reset your password",
        intro=f"Hi {user_name}, click the button below to choose a new password for your ComputeTorrent account.",
        cta_label="Reset Password",
        cta_url=reset_url,
        footer_note="This reset link expires in 30 minutes and can only be used once. If you did not request this, ignore this email.",
    )
    result = send_email(to_email, subject, text_body, html_body)
    if result["mode"] == "disabled":
        _log_link("password reset", to_email, reset_url)
    return result
