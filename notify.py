from __future__ import annotations
"""
Notification helpers. Two channels used here:
  - ntfy: self-hosted push (poke + critical tiers)
  - AWS SNS: SMS, critical tier only

SES (digest email) lives in digest.py since it has its own formatting needs.
"""
import logging

import boto3
import requests

from config import (
    AWS_REGION,
    NTFY_TOPIC_CRITICAL,
    NTFY_TOPIC_POKE,
    NTFY_URL,
    SNS_CRITICAL_PHONE_NUMBER,
)

log = logging.getLogger(__name__)

_sns_client = None


def _sns():
    global _sns_client
    if _sns_client is None:
        _sns_client = boto3.client("sns", region_name=AWS_REGION)
    return _sns_client


def push_ntfy(title: str, message: str, url: str = None, critical: bool = False):
    topic = NTFY_TOPIC_CRITICAL if critical else NTFY_TOPIC_POKE
    headers = {
        "Title": title,
        "Priority": "urgent" if critical else "default",
    }
    if url:
        headers["Click"] = url
    try:
        resp = requests.post(
            f"{NTFY_URL.rstrip('/')}/{topic}",
            data=message.encode("utf-8"),
            headers=headers,
            timeout=10,
        )
        resp.raise_for_status()
        log.info("ntfy push OK topic=%s title=%r", topic, title)
    except Exception:
        log.exception("ntfy push FAILED topic=%s title=%r", topic, title)


def send_sms(message: str):
    if not SNS_CRITICAL_PHONE_NUMBER:
        log.warning("SNS_CRITICAL_PHONE_NUMBER not set, skipping SMS: %s", message)
        return
    try:
        _sns().publish(PhoneNumber=SNS_CRITICAL_PHONE_NUMBER, Message=message)
    except Exception:
        log.exception("SNS SMS send failed")


def notify(tier: str, title: str, message: str, url: str = None):
    """
    tier: 'poke' or 'critical'. Digest-tier events are handled separately
    by the digest job (they get logged, not pushed here).
    """
    if tier == "critical":
        push_ntfy(title, message, url=url, critical=True)
        sms_text = f"{title}: {message}"
        if url:
            sms_text += f" {url}"
        send_sms(sms_text[:300])
    elif tier == "poke":
        push_ntfy(title, message, url=url, critical=False)
    else:
        log.debug("Tier %s not pushed live, digest-only: %s", tier, title)
