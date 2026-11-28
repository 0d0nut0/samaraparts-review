"""Message delivery checks against disposable PostgreSQL, never the shop DB."""
import asyncio
import os
import sys
import unittest

from sqlalchemy import delete, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.chat import ChatMessage, ChatThread
from app.services import chat

TEST_DB = os.environ.get('PARTS_TEST_DATABASE_URL')
if TEST_DB and not (make_url(TEST_DB).database or '').endswith('_test'):
    raise RuntimeError('Chat tests require a disposable database ending in _test')


@unittest.skipUnless(TEST_DB, 'Needs disposable PARTS_TEST_DATABASE_URL')
class ChatDeliveryTest(unittest.IsolatedAsyncioTestCase):
    if sys.platform == 'win32':
        loop_factory = asyncio.SelectorEventLoop

    async def asyncSetUp(self):
        self.engine = create_async_engine(TEST_DB.replace('postgresql://', 'postgresql+psycopg://'), poolclass=NullPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            thread = ChatThread()
            db.add(thread)
            await db.commit()
            self.thread_id = thread.id

    async def asyncTearDown(self):
        async with self.sessions() as db:
            await db.execute(delete(ChatMessage).where(ChatMessage.thread_id == self.thread_id))
            await db.execute(delete(ChatThread).where(ChatThread.id == self.thread_id))
            await db.commit()
        await self.engine.dispose()

    async def test_two_sessions_with_stale_objects_do_not_lose_unread_increment(self):
        async with self.sessions() as first, self.sessions() as second:
            a = await first.get(ChatThread, self.thread_id)
            b = await second.get(ChatThread, self.thread_id)
            await chat.add_message(first, a, 'staff', 'first')
            await first.commit()
            await chat.add_message(second, b, 'staff', 'second')
            await second.commit()
        async with self.sessions() as db:
            self.assertEqual((await db.get(ChatThread, self.thread_id)).unread_client, 2)

    async def test_unreceived_response_and_unread_later_pages_are_not_acknowledged(self):
        async with self.sessions() as db:
            thread = await db.get(ChatThread, self.thread_id)
            rows = [ChatMessage(thread_id=thread.id, sender='staff', text=str(i)) for i in range(205)]
            db.add_all(rows)
            thread.unread_client = 205
            await db.commit()
            first, more = await chat.message_page(db, thread, 0, reader='client')
            await db.commit()
            self.assertEqual((len(first), more, thread.unread_client), (200, True, 205))
            repeated, _ = await chat.message_page(db, thread, 0, reader='client')
            await db.commit()
            self.assertEqual([m.id for m in repeated], [m.id for m in first])
            self.assertEqual(thread.unread_client, 205)
            last, more = await chat.message_page(db, thread, first[-1].id, reader='client')
            await db.commit()
            self.assertEqual((len(last), more, thread.unread_client), (5, False, 5))
            empty, more = await chat.message_page(db, thread, last[-1].id, reader='client')
            await db.commit()
            self.assertEqual((empty, more, thread.unread_client), ([], False, 0))

    async def test_reply_waiting_on_read_ack_remains_unread(self):
        async with self.sessions() as seed:
            thread = await seed.get(ChatThread, self.thread_id)
            sent = await chat.add_message(seed, thread, 'staff', 'already shown')
            await seed.commit()
        async with self.sessions() as reader, self.sessions() as writer:
            stale = await writer.get(ChatThread, self.thread_id)
            thread = await reader.get(ChatThread, self.thread_id)
            await chat.message_page(reader, thread, sent.id, reader='client')
            writer_pid = asyncio.get_running_loop().create_future()
            async def reply():
                writer_pid.set_result((await writer.execute(select(func.pg_backend_pid()))).scalar_one())
                await chat.add_message(writer, stale, 'staff', 'arrived while reading')
                await writer.commit()
            pending = asyncio.create_task(reply())
            try:
                pid = await asyncio.wait_for(writer_pid, timeout=5)
                # Observe the actual PostgreSQL wait, not merely a slow task.
                async with self.sessions() as observer:
                    async def wait_for_block():
                        while not pending.done():
                            blocked = (await observer.execute(select(func.cardinality(func.pg_blocking_pids(pid))))).scalar_one()
                            if blocked:
                                return
                            await asyncio.sleep(0.02)
                        self.fail('Writer finished before acquiring the reader-held row lock')
                    await asyncio.wait_for(wait_for_block(), timeout=5)
                self.assertFalse(pending.done())
            finally:
                await reader.commit()
                await asyncio.wait_for(pending, timeout=5)
        async with self.sessions() as db:
            self.assertEqual((await db.get(ChatThread, self.thread_id)).unread_client, 1)
            last = (await db.execute(select(ChatMessage).where(ChatMessage.thread_id == self.thread_id)
                                     .order_by(ChatMessage.id.desc()).limit(1))).scalar_one()
            self.assertEqual(last.text, 'arrived while reading')

    async def test_system_message_does_not_clear_or_increase_reply_counter(self):
        async with self.sessions() as db:
            thread = await db.get(ChatThread, self.thread_id)
            reply = await chat.add_message(db, thread, 'staff', 'unread reply')
            await chat.add_message(db, thread, 'system', 'closed')
            await db.commit()
            self.assertEqual(thread.unread_client, 1)
            batch, more = await chat.message_page(db, thread, 0, reader='client')
            await db.commit()
            self.assertEqual([m.sender for m in batch], ['staff', 'system'])
            self.assertFalse(more)
            self.assertEqual(thread.unread_client, 1)
            await chat.message_page(db, thread, reply.id, reader='client')
            await db.commit()
            self.assertEqual(thread.unread_client, 0)
