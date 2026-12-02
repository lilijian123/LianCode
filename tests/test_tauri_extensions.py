import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.storage import Store


class DesktopExtensionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        self.store = Store(root / 'state.db')
        self.project = str(root / 'first')
        self.other = str(root / 'other')
        self.store.save('ui', 'projects', [self.project, self.other])

    async def asyncSetUp(self):
        sidecar = DesktopSessionServer(self.store, 'desktop-test', None, None)
        self.addAsyncCleanup(sidecar.close)
        listener = await sidecar.start()
        self.addAsyncCleanup(listener.wait_closed)
        self.addCleanup(listener.close)
        self.reader, self.writer = await asyncio.open_connection(*listener.sockets[0].getsockname())
        self.addAsyncCleanup(self.writer.wait_closed)
        self.addCleanup(self.writer.close)
        self.assertEqual(await self.request('auth', token='desktop-test'), {'ok': True})

    async def request(self, op, **fields):
        self.writer.write(json.dumps({'op': op, **fields}).encode() + b'\n')
        await self.writer.drain()
        return json.loads(await asyncio.wait_for(self.reader.readline(), 10))

    async def test_skill_and_subagent_share_existing_setting_records(self):
        records = {
            'skills': {'description': 'Format reports', 'body': '# Format', 'enabled': True},
            'agents': {'role': 'Review changes', 'tools': ['read_file'], 'enabled': False},
        }
        for category, record in records.items():
            self.assertTrue((await self.request('save_extension', category=category, name='review', record=record))['ok'])
            self.assertEqual(self.store.settings(category), {'review': record})
            self.assertFalse((await self.request('save_extension', category=category, name='review', record=record))['ok'])
            self.assertTrue((await self.request('save_extension', category=category, name='review',
                                                record=dict(record, enabled=True), editing=True))['ok'])
        settings = await self.request('list_extensions', project=self.project)
        self.assertEqual(settings['extensions']['skills']['review'], records['skills'])
        self.assertIn('read_file', settings['tools'])
        await self.request('delete_extension', category='agents', name='review')
        self.assertEqual(self.store.settings('agents'), {})

    async def test_mcp_discovery_caches_tools_for_the_saved_endpoint(self):
        mcp = FastMCP('fixture', stateless_http=True, json_response=True)
        calls = []

        @mcp.tool()
        def lookup(query: str) -> str:
            calls.append(query)
            return query

        server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level='critical'))
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            endpoint = f'http://127.0.0.1:{listener.getsockname()[1]}/mcp'
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(0.02)
                record = {'endpoint': endpoint, 'enabled': True}
                await self.request('save_extension', category='mcp', name='local', record=record)
                result = await self.request('test_mcp', category='mcp', name='local')
            finally:
                server.should_exit = True
                await serving
        self.assertTrue(result['connected'])
        self.assertEqual([tool['name'] for tool in result['tools']], ['lookup'])
        self.assertEqual(self.store.settings('mcp')['local']['tools'], result['tools'])
        self.assertEqual(calls, [])
        await self.request('save_extension', category='mcp', name='local', editing=True,
                           record=dict(record, endpoint='https://example.test/mcp'))
        self.assertEqual(self.store.settings('mcp')['local']['tools'], [])
        invalid = await self.request('save_extension', category='mcp', name='local', editing=True,
                                     record=dict(record, endpoint='file:///etc/hosts'))
        self.assertFalse(invalid['ok'])

    async def test_memory_is_searchable_only_in_its_own_project(self):
        memory = {'title': '', 'body': 'Display prices in cents.\nRound once.', 'pinned': True, 'enabled': True}
        created = await self.request('save_memory', project=self.project, record=memory)
        key = created['id']
        results = await self.request('list_memory', project=self.project, query='cents')
        row = results['memories'][0]
        self.assertEqual((row['id'], row['title'], row['pinned'], row['source']),
                         (key, 'Display prices in cents.', 1, '手动'))
        self.assertEqual((await self.request('list_memory', project=self.other, query='cents'))['memories'], [])
        self.assertFalse((await self.request('save_memory', project=self.other, id=key, record=memory))['ok'])
        await self.request('delete_memory', project=self.other, id=key)
        self.assertTrue((await self.request('save_memory', project=self.project, id=key,
                                            record=dict(memory, body='Display prices in dollars.', enabled=False)))['ok'])
        self.assertEqual((await self.request('list_memory', project=self.project, query='dollars'))['memories'], [])
        self.assertEqual((await self.request('list_memory', project=self.project))['memories'][0]['enabled'], 0)
        await self.request('delete_memory', project=self.project, id=key)
        self.assertEqual((await self.request('list_memory', project=self.project))['memories'], [])
