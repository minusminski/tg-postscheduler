import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(input("API_ID: ").strip())
API_HASH = input("API_HASH: ").strip()


async def main():
    async with TelegramClient(StringSession(), API_ID, API_HASH) as client:
        print("\n=== STRING_SESSION (добавь в GitHub Secrets, никому не отправляй) ===")
        print(client.session.save())

        print("\n=== Последние 100 диалогов (ID для GitHub Secrets) ===")
        async for d in client.iter_dialogs(limit=100):
            if d.is_channel and not d.is_group:
                kind = "CHANNEL"
            elif d.is_group:
                kind = "GROUP  "
            else:
                kind = "USER   "
            print(f"{d.id:>15} | {kind} | {d.name}")


if __name__ == "__main__":
    asyncio.run(main())
