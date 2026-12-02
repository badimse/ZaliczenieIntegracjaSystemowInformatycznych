"""
Moduł odporności i niezawodnej komunikacji (Resilience & EIP):
- Retry Pattern z wykładniczym opóźnieniem (Exponential Backoff)
- Message Buffer (Store-and-Forward) z routingiem po kanale (Content-Based Router)
"""

import json
import logging
import os
import time
from collections import deque
from datetime import datetime, timezone
from functools import wraps

logger = logging.getLogger(__name__)


def retry_with_backoff(
    max_retries=3,
    base_delay=0.5,
    backoff_factor=2.0,
    exceptions=(Exception,),
):
    """
    Wzorzec Retry Pattern z wykładniczym opóźnieniem (Exponential Backoff).
    Ponawia operację w przypadku chwilowej niedostępności usługi zewnętrznej lub bazy.
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            delay = base_delay
            last_exception = None

            for attempt in range(1, max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as exc:
                    last_exception = exc
                    logger.warning(
                        f"[RETRY] Próba {attempt}/{max_retries} dla '{func.__name__}' nie powiodła się: {exc}"
                    )
                    if attempt < max_retries:
                        time.sleep(delay)
                        delay *= backoff_factor

            logger.error(
                f"[RETRY] Wyczerpano limit {max_retries} prób dla '{func.__name__}'."
            )
            raise last_exception

        return wrapper
    return decorator


class MessageBuffer:
    """
    Bufor komunikatów (Store-and-Forward) na wypadek awarii usługi docelowej
    (np. serwera SMTP, bramki Stripe lub węzła bazodanowego Master).
    """

    def __init__(self, max_size=500, persist_path=None):
        self._queue = deque(maxlen=max_size)
        self.persist_path = persist_path

    def enqueue(self, channel: str, payload: dict, reason: str = "") -> dict:
        message = {
            "id": f"msg_{int(time.time() * 1000)}_{len(self._queue)}",
            "channel": channel,
            "payload": payload,
            "reason": reason,
            "attempts": 0,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "buffered",
        }
        self._queue.append(message)
        self._persist()
        logger.warning(
            f"[BUFFER] Zbuforowano wiadomość {message['id']} (kanał: {channel}, powód: {reason})"
        )
        return message

    def flush(self, handler_map: dict) -> dict:
        """
        Przetwarza zbuforowane komunikaty przy użyciu wzorca Content-Based Router
        (kieruje komunikat do odpowiedniego handlera na podstawie pola 'channel').
        """
        processed = 0
        failed = 0
        remaining = deque(maxlen=self._queue.maxlen)

        while self._queue:
            msg = self._queue.popleft()
            handler = handler_map.get(msg["channel"])

            if not handler:
                remaining.append(msg)
                continue

            try:
                msg["attempts"] += 1
                handler(msg["payload"])
                msg["status"] = "delivered"
                processed += 1
            except Exception as exc:
                msg["reason"] = str(exc)
                remaining.append(msg)
                failed += 1

        self._queue = remaining
        self._persist()
        return {
            "processed": processed,
            "failed": failed,
            "pending": len(self._queue),
        }

    def size(self) -> int:
        return len(self._queue)

    def clear(self):
        self._queue.clear()
        self._persist()

    def get_stats(self) -> dict:
        channels = {}
        for msg in self._queue:
            ch = msg["channel"]
            channels[ch] = channels.get(ch, 0) + 1
        return {
            "pending_messages": len(self._queue),
            "by_channel": channels,
        }

    def _persist(self):
        if self.persist_path:
            os.makedirs(os.path.dirname(self.persist_path), exist_ok=True)
            with open(self.persist_path, "w", encoding="utf-8") as f:
                json.dump(list(self._queue), f, ensure_ascii=False, indent=2)


# Globalna instancja bufora dla całej aplikacji
event_buffer = MessageBuffer(max_size=500)