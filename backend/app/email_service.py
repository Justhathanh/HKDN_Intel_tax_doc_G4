import os
import smtplib
from email.message import EmailMessage


def email_sender_configured() -> bool:
    if not os.getenv("SMTP_USER", "").strip() or not os.getenv("SMTP_APP_PASSWORD", "").strip():
        return False
    try:
        return 1 <= int(os.getenv("SMTP_PORT", "587")) <= 65535
    except ValueError:
        return False


def send_email(recipient: str, subject: str, body: str) -> None:
    username = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_APP_PASSWORD", "").replace(" ", "")
    host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError as exc:
        raise RuntimeError("SMTP_PORT không hợp lệ.") from exc

    if not username or not password:
        raise RuntimeError("Chưa cấu hình SMTP_USER và SMTP_APP_PASSWORD.")

    message = EmailMessage()
    message["From"] = username
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    with smtplib.SMTP(host, port, timeout=10) as connection:
        connection.ehlo()
        connection.starttls()
        connection.ehlo()
        connection.login(username, password)
        connection.send_message(message)
