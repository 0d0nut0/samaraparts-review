import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.routers.chat import chat_send, chat_state


class GuestChatContactsTest(unittest.IsolatedAsyncioTestCase):
    def request(self, body):
        return SimpleNamespace(session={}, client=SimpleNamespace(host='127.0.0.1'),
                               json=AsyncMock(return_value=body))

    async def test_guest_cannot_send_without_valid_contacts(self):
        db = SimpleNamespace(commit=AsyncMock())
        for body in ({'text': 'Здравствуйте'}, {'text': 'Вопрос', 'name': 'А', 'phone': '123'},
                     {'text': 'Вопрос', 'name': 'Алексей', 'phone': '12345'}):
            with self.subTest(body=body), patch('app.routers.chat.chat.find_thread', AsyncMock(return_value=None)), \
                 patch('app.routers.chat.chat.get_or_create_thread', AsyncMock()) as create, \
                 patch('app.routers.chat.chat.rate_limited', return_value=False):
                response = await chat_send(self.request(body), db)
                self.assertEqual(response.status_code, 400)
                create.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_guest_contacts_and_number_are_saved_with_first_message(self):
        thread = SimpleNamespace(id=42, name=None, phone=None, unread_staff=0)
        message = SimpleNamespace(text='Здравствуйте')
        db = SimpleNamespace(commit=AsyncMock())
        body = {'text': message.text, 'name': 'Алексей', 'phone': '+7 (999) 123-45-67'}
        with patch('app.routers.chat.chat.find_thread', AsyncMock(return_value=None)), \
             patch('app.routers.chat.chat.get_or_create_thread', AsyncMock(return_value=thread)), \
             patch('app.routers.chat.chat.rate_limited', return_value=False), \
             patch('app.routers.chat.chat.add_message', AsyncMock(return_value=message)), \
             patch('app.routers.chat.chat.serialize', return_value={'id': 7}), \
             patch('app.routers.chat.telegram.fire'), \
             patch('app.routers.chat.telegram.notify_chat_message', new=Mock(return_value=None)):
            response = await chat_send(self.request(body), db)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'"thread_id":42', response.body)
        self.assertEqual((thread.name, thread.phone), (body['name'], body['phone']))
        db.commit.assert_awaited_once()

    async def test_old_guest_thread_without_name_still_requires_contacts(self):
        thread = SimpleNamespace(id=1, user_id=None, name=None, phone='+79991234567',
                                 status=SimpleNamespace(name='OPEN'), unread_client=0)
        with patch('app.routers.chat.chat.find_thread', AsyncMock(return_value=thread)), \
             patch('app.routers.chat.chat.message_page', AsyncMock(return_value=([], False))):
            response = await chat_state(self.request({}), db=SimpleNamespace())
        self.assertIn(b'"has_contact":false', response.body)
