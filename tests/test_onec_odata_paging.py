"""OData failures should stop safely instead of looping or importing partial data."""
import unittest

import httpx

from app.services.onec_odata import OneCClient


class ODataPagingGuards(unittest.TestCase):
    def make_client(self, handler):
        return OneCClient('https://onec.example/odata/standard.odata/',
                          'api', 'secret', transport=httpx.MockTransport(handler))

    def test_duplicate_full_page_fails_closed(self):
        calls = []
        def repeating(request):
            calls.append(request)
            return httpx.Response(200, json={'value': [{'id': i} for i in range(1000)]})
        client = self.make_client(repeating)
        try:
            with self.assertRaisesRegex(ValueError, 'repeated a page'):
                client.rows('Catalog_Test')
            self.assertEqual(len(calls), 2)
        finally:
            client.close()

    def test_malformed_page_fails_closed(self):
        for response in ({'value': 'incorrect'}, {'value': [{'id': 1}, 'bad']},
                         {'value': [{'id': i} for i in range(1001)]}, {}):
            with self.subTest(response_type=type(response.get('value')).__name__):
                client = self.make_client(lambda request: httpx.Response(200, json=response))
                try:
                    with self.assertRaises(ValueError):
                        client.rows('Catalog_Test')
                finally:
                    client.close()

    def test_normal_two_page_odata_reads_both(self):
        def handler(request):
            skip = int(request.url.params['$skip'])
            rows = [{'id': i} for i in range(skip, min(skip + 1000, 1002))]
            return httpx.Response(200, json={'value': rows})
        client = self.make_client(handler)
        try:
            result = client.rows('Catalog_Test')
            self.assertEqual(len(result), 1002)
            self.assertEqual(result[-1]['id'], 1001)
        finally:
            client.close()

    def test_server_driven_next_link_follows_all_pages_even_if_under_1000_rows(self):
        calls = []
        def handler(request):
            calls.append(str(request.url))
            if '$skiptoken' in request.url.params:
                return httpx.Response(200, json={'value': [{'id': 2}]})
            return httpx.Response(200, json={
                'value': [{'id': 0}, {'id': 1}],
                '@odata.nextLink': 'Catalog_Test?$skiptoken=cursor',
            })
        client = self.make_client(handler)
        try:
            self.assertEqual([row['id'] for row in client.rows('Catalog_Test')], [0, 1, 2])
            self.assertEqual(len(calls), 2)
        finally:
            client.close()

    def test_next_link_must_not_send_onec_credentials_to_another_origin(self):
        calls = []
        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json={
                'value': [{'id': 0}],
                '@odata.nextLink': 'https://evil.example/steal',
            })
        client = self.make_client(handler)
        try:
            with self.assertRaisesRegex(ValueError, 'outside'):
                client.rows('Catalog_Test')
            self.assertEqual(len(calls), 1)
        finally:
            client.close()

    def test_next_link_loop_fails_closed(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={
                'value': [{'id': len(calls)}],
                '@odata.nextLink': 'Catalog_Test?$skiptoken=same',
            })
        client = self.make_client(handler)
        try:
            with self.assertRaisesRegex(ValueError, 'loop'):
                client.rows('Catalog_Test')
            self.assertEqual(len(calls), 2)
        finally:
            client.close()
