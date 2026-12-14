import os
import requests

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


def send_email(to_email, subject, body):

    api_key = os.getenv("BREVO_API_KEY")
    sender_email = os.getenv("MAIL_USERNAME")

    if not api_key:
        raise RuntimeError("BREVO_API_KEY is not set.")
    if not sender_email:
        raise RuntimeError("MAIL_USERNAME is not set.")
    if not to_email:
        raise RuntimeError("Recipient email is not set.")

    headers = {
        "accept": "application/json",
        "api-key": api_key,
        "content-type": "application/json",
    }

    data = {
        "sender": {
            "name": "Veloxa",
            "email": sender_email,
        },
        "to": [
            {
                "email": to_email,
            }
        ],
        "subject": subject,
        "textContent": body,
    }

    response = requests.post(BREVO_API_URL, headers=headers, json=data, timeout=15)
    response.raise_for_status()