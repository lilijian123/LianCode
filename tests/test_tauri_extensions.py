import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import uvicorn
from mcp.server.fastmcp import FastMCP

from liancode.agent.desktop_bridge import DesktopSessionServer
from liancode.memory.project import project_context_sections
from liancode.storage import Store
from liancode.tools import Tools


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

    async def test_approved_file_and_manual_note_share_listing_search_and_recall(self):
        root = Path(self.project)
        root.mkdir()
        approval = AsyncMock(return_value=True)
        tools = Tools(root, approval, lambda *_: None, self.store)
        result = await tools.invoke('suggest_memory', {
            'kind': 'decision', 'title': '季度报告', 'text': '季度报告使用蓝色标题',
        }, return_outcome=True)
        self.assertEqual(result.status, 'completed')
        approval.assert_awaited_once()
        source, = (root / '.harness' / 'memory').glob('*.json')
        original = source.read_bytes()
        manual = {'title': '季度报告', 'body': '季度报告保留两位小数', 'enabled': True, 'pinned': True}
        key = (await self.request('save_memory', project=self.project, record=manual))['id']
        file_key = f'file:{source.stem}'
        for query in ('', '季度报告'):
            listed = await self.request('list_memory', project=self.project, query=query)
            by_id = {item['id']: item for item in listed['memories']}
            self.assertEqual(set(by_id), {file_key, key})
            self.assertEqual(by_id[file_key]['origin'], 'file')
            self.assertEqual(by_id[file_key]['source'], '项目文件')
            self.assertTrue(by_id[file_key]['read_only'])
            self.assertEqual(by_id[key]['origin'], 'sqlite')
            self.assertEqual(by_id[key]['source'], '手动')
            self.assertFalse(by_id[key]['read_only'])
            self.assertEqual((await self.request('list_memory', project=self.other, query=query))['memories'], [])
        restored = Store(self.store.path)
        _, recalled, ids = project_context_sections(restored, root, '季度报告', 8192)
        self.assertEqual(ids, [key, file_key])
        tool_text = await tools.invoke('search_memory', {'query': '季度报告'})
        for text in (recalled, tool_text):
            self.assertIn('SQLite · 季度报告', text)
            self.assertIn('项目文件 · 季度报告', text)
            self.assertIn('蓝色标题', text)
            self.assertIn('保留两位小数', text)
        for op in ('save_memory', 'delete_memory'):
            self.assertFalse((await self.request(op, project=self.project, id=file_key, record=manual))['ok'])
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual([row['id'] for row in restored.memories(self.project)], [key])
        self.store.save('workbench', 'project_memory', False)
        self.assertEqual(project_context_sections(restored, root, '季度报告', 8192)[2], [])
        self.assertNotIn('蓝色标题', await tools.invoke('search_memory', {'query': '季度报告'}))
        self.assertEqual(len((await self.request('list_memory', project=self.project))['memories']), 2)

    async def test_disabled_corrupt_or_sensitive_records_are_never_recalled(self):
        root = Path(self.project)
        folder = root / '.harness' / 'memory'
        folder.mkdir(parents=True)
        note = {'kind': 'decision', 'title': '茶会', 'body': '茶会通知', 'source': 'ignored', 'id': 1}
        private = 'token: 示例占位符'
        for i, entry in enumerate((note, dict(note, enabled=False), dict(note, body=private),
                                   dict(note, title=[]), dict(note, body='\ud800'), dict(note, kind='unknown'))):
            (folder / f'note{i}.json').write_text(json.dumps(entry), encoding='utf-8')
        (folder / 'bad.json').write_text('{', encoding='utf-8')
        self.store.save_memory(self.project, None, '茶会', private, True, True)
        db_count = len(self.store.memories(self.project))
        record = dict(note, enabled=True, pinned=False, body=private)
        reply = await self.request('save_memory', project=self.project, record=record)
        self.assertEqual(reply, {'ok': False, 'error': 'memory_sensitive'})
        self.assertEqual(len(self.store.memories(self.project)), db_count)
        items = (await self.request('list_memory', project=self.project))['memories']
        self.assertEqual(sorted(bool(item['enabled']) for item in items), [False, True])
        self.assertTrue(all(item['read_only'] and item['source'] == '项目文件' for item in items))
        visible, = (await self.request('list_memory', project=self.project, query='茶会'))['memories']
        _, context, ids = project_context_sections(self.store, root, '茶会', 4096)
        self.assertEqual(ids, [visible['id']])
        tools = Tools(root, None, lambda *_: None, self.store)
        output = await tools.invoke('search_memory', {'query': '茶会'})
        for text in (context, output):
            self.assertNotIn(private, text)
            self.assertEqual(text.count('茶会通知'), 1)
        self.assertEqual(len(self.store.memories(self.project)), db_count)
        self.assertEqual(len(list(folder.glob('*.json'))), 7)

    async def test_list_memory_is_not_limited_to_the_recall_window(self):
        root = Path(self.project)
        folder = root / '.harness' / 'memory'
        folder.mkdir(parents=True)
        for i in range(12):
            item = {'kind': 'preference', 'title': f'月报{i}', 'body': '月报'}
            (folder / f'{i}.json').write_text(json.dumps(item), encoding='utf-8')
        for q in ('', '月报'):
            self.assertEqual(len((await self.request('list_memory', project=self.project, query=q))['memories']), 12)
        self.assertEqual(len(project_context_sections(self.store, root, '月报', 8192)[2]), 8)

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
