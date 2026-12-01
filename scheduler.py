import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from telethon import TelegramClient, helpers, utils
from telethon.errors import ChatForwardsRestrictedError, FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.functions.messages import (
    ForwardMessagesRequest,
    GetScheduledHistoryRequest,
)
from telethon.tl.types import Message


def load_dotenv(path: str = ".env") -> None:
    env_file = Path(path)
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_id_set(raw: str | None) -> set[int]:
    if not raw:
        return set()
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


load_dotenv()

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
STRING_SESSION = os.environ["STRING_SESSION"]

INBOX_CHAT_ID = int(os.environ["INBOX_CHAT_ID"])
TARGET_CHANNEL_ID = int(os.environ["TARGET_CHANNEL_ID"])
KEEP_SOURCE_IDS = parse_id_set(os.getenv("KEEP_SOURCE_IDS"))

START_HOUR = int(os.getenv("START_HOUR") or "7")
END_HOUR = int(os.getenv("END_HOUR") or "0")  # 0 или 24 = полночь (00:00)
INTERVAL_MINUTES = int(os.getenv("INTERVAL_MINUTES") or "60")
TZ = ZoneInfo(os.getenv("TIMEZONE") or "Europe/Minsk")
MAX_SCHEDULED = 100


def is_whitelisted(msg: Message) -> bool:
    if not KEEP_SOURCE_IDS or not msg.fwd_from or not msg.fwd_from.from_id:
        return False
    return utils.get_peer_id(msg.fwd_from.from_id) in KEEP_SOURCE_IDS


def find_next_slot(last_slot: datetime | None, now: datetime) -> datetime:
    min_time = now + timedelta(minutes=2)
    if last_slot and last_slot >= min_time:
        min_time = last_slot + timedelta(seconds=1)

    start_date = min_time.date() - timedelta(days=1)
    step = timedelta(minutes=INTERVAL_MINUTES)

    for day_offset in range(60):
        d = start_date + timedelta(days=day_offset)
        slot = datetime(d.year, d.month, d.day, START_HOUR, 0, tzinfo=TZ)

        if END_HOUR == 24:
            day_end = datetime(d.year, d.month, d.day, 0, 0, tzinfo=TZ) + timedelta(days=1)
        elif END_HOUR <= START_HOUR:
            day_end = datetime(d.year, d.month, d.day, END_HOUR, 0, tzinfo=TZ) + timedelta(days=1)
        else:
            day_end = datetime(d.year, d.month, d.day, END_HOUR, 0, tzinfo=TZ)

        while slot <= day_end:
            if slot >= min_time:
                return slot
            slot += step

    raise RuntimeError("Не удалось вычислить следующий слот расписания")


async def run() -> None:
    async with TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH) as client:
        # Прогреваем кэш диалогов (нужно на чистых раннерах GitHub Actions)
        await client.get_dialogs()

        inbox = await client.get_input_entity(INBOX_CHAT_ID)
        target = await client.get_input_entity(TARGET_CHANNEL_ID)

        raw_msgs = [
            m
            async for m in client.iter_messages(inbox, reverse=True)
            if isinstance(m, Message) and (m.media or m.message)
        ]
        if not raw_msgs:
            print("Приёмник пуст.")
            return

        # Склеиваем альбомы по grouped_id, сохраняя хронологию
        posts: list[list[Message]] = []
        albums: dict[int, list[Message]] = {}
        for msg in raw_msgs:
            if msg.grouped_id:
                if msg.grouped_id not in albums:
                    albums[msg.grouped_id] = []
                    posts.append(albums[msg.grouped_id])
                albums[msg.grouped_id].append(msg)
            else:
                posts.append([msg])

        # Читаем текущую отложку канала
        history = await client(GetScheduledHistoryRequest(peer=target, hash=0))
        scheduled_msgs = [m for m in history.messages if isinstance(m, Message)]
        scheduled_count = len(scheduled_msgs)
        last_slot = max((m.date.astimezone(TZ) for m in scheduled_msgs), default=None)

        for post in posts:
            if scheduled_count + len(post) > MAX_SCHEDULED:
                print(
                    f"Лимит отложки (100 сообщений) достигнут. Осталось в приёмнике: {len(post)}+ шт."
                )
                break

            keep_source = any(is_whitelisted(m) for m in post)
            slot = find_next_slot(last_slot, datetime.now(TZ))
            msg_ids = [m.id for m in post]
            schedule_utc = slot.astimezone(timezone.utc)

            forwarded = False
            for attempt in range(2):
                try:
                    await client(
                        ForwardMessagesRequest(
                            from_peer=inbox,
                            id=msg_ids,
                            random_id=[helpers.generate_random_long() for _ in msg_ids],
                            to_peer=target,
                            drop_author=not keep_source,
                            drop_media_captions=not keep_source,
                            schedule_date=schedule_utc,
                        )
                    )
                    forwarded = True
                    break
                except FloodWaitError as e:
                    if attempt == 1:
                        raise
                    print(f"FloodWait {e.seconds}s — жду...")
                    await asyncio.sleep(e.seconds + 1)
                except ChatForwardsRestrictedError:
                    print(f"Пропуск {msg_ids}: пересылка защищена в исходном чате.")
                    break

            if forwarded:
                await client.delete_messages(inbox, msg_ids)
                scheduled_count += len(post)
                last_slot = slot
                mode = "KEEP" if keep_source else "CLEAN"
                print(f"OK [{mode} | {len(post)} шт.] -> {slot:%d.%m.%Y %H:%M}")
                await asyncio.sleep(1.5)


if __name__ == "__main__":
    asyncio.run(run())
