"""Tell staff about questions the bot got wrong, through a Power Automate flow.

The flow starts with "When a Teams webhook request is received". Its link goes in
ALERT_WEBHOOK_URL. With no link set, nothing is sent.

python -m server.alerts     send a test message
"""
import logging

import httpx

from server import config, db

log = logging.getLogger("campus-bot")
REASONS = {"not_found": "The bot couldn't answer this", "wrong": "A student marked this wrong"}


def message(reason, question, answer):
    """An Adaptive Card for Teams. The plain fields are there for other steps, like Excel."""
    return {
        "type": "message",
        "reason": REASONS[reason],
        "question": question,
        "answer": answer,
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": [
                    {"type": "TextBlock", "text": REASONS[reason], "weight": "Bolder"},
                    # RichTextBlock shows text as is, so a student can't post links or formatting
                    {"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": question}]},
                    {"type": "RichTextBlock", "inlines": [
                        {"type": "TextRun", "text": f"Bot said: {answer[:500]}",
                         "isSubtle": True}]},
                ],
            },
        }],
    }


def send(reason, question, answer):
    if not config.ALERT_WEBHOOK_URL:
        return False
    try:
        r = httpx.post(config.ALERT_WEBHOOK_URL, json=message(reason, question, answer), timeout=10)
        r.raise_for_status()
    except httpx.HTTPError as e:
        # the link works like a password, and it's part of httpx's message, so only log the type
        log.error("alert not sent: %s", type(e).__name__)
        return False
    return True


def alert(question_id, reason):
    """One alert per question, however many times it gets marked, and only so many a day."""
    if not config.ALERT_WEBHOOK_URL:
        return
    with db.connect() as conn:
        row = conn.execute("UPDATE questions SET alerted_at = now() WHERE id = %s "
                           "AND alerted_at IS NULL AND (SELECT count(*) FROM questions "
                           "WHERE alerted_at > now() - interval '1 day') < %s "
                           "RETURNING question, answer",
                           (question_id, config.ALERTS_PER_DAY)).fetchone()
        conn.commit()
        if row and not send(reason, row["question"], row["answer"]):
            conn.execute("UPDATE questions SET alerted_at = NULL WHERE id = %s", (question_id,))


if __name__ == "__main__":
    if not config.ALERT_WEBHOOK_URL:
        raise SystemExit("ALERT_WEBHOOK_URL is not set in .env")
    ok = send("not_found", "Test question from Front Desk", "This is only a test.")
    print("sent, check Teams" if ok else "not sent, check the link")
