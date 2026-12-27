import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sources import block
from viewer import Store


class StoreWriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cache = root / 'cache'
        cache.mkdir()
        self.config_path = cache / 'config.json'
        self.saved = {
            'sources': [{'id': 'sample', 'kind': 'cursor', 'path': str(root / 'sample'), 'enabled': False}],
            'tags': {'garden': ['seedling']},
        }
        self.config_path.write_text(json.dumps(self.saved), encoding='utf-8')
        self.store = Store(argparse.Namespace(data_dir=str(cache)))

    def test_failed_config_replace_preserves_sources_and_tags_until_retry(self):
        updated = {'sources': [], 'tags': {'weather': ['rain']}}
        with patch('sources.os.replace', side_effect=OSError('replace failed')):
            with self.assertRaisesRegex(OSError, 'replace failed'):
                self.store.save_config(updated)

        self.assertEqual(json.loads(self.config_path.read_text(encoding='utf-8')), self.saved)
        self.assertEqual(self.store.config, self.saved)
        self.store.save_config(updated)
        self.assertEqual(json.loads(self.config_path.read_text(encoding='utf-8')), updated)
        self.assertEqual(self.store.config, updated)

    def test_interrupted_replacement_keeps_transcript_and_search_together(self):
        self.store.put('sample', 'one', {'title': 'Saved'}, [block('perennial')])

        def interrupted():
            yield block('unfinished')
            raise OSError('input interrupted')

        with self.assertRaisesRegex(OSError, 'input interrupted'):
            self.store.put('sample', 'one', {'title': 'Draft'}, interrupted())

        result = self.store.session('sample:one')
        self.assertEqual(result['session']['title'], 'Saved')
        self.assertEqual([b['text'] for b in result['blocks']], ['perennial'])
        self.assertEqual(self.store.listing({'q': 'perennial'})['total'], 1)
        self.assertEqual(self.store.listing({'q': 'unfinished'})['total'], 0)

    def test_replacement_removes_old_search_hits_and_exports_complete_tool_text(self):
        self.store.put('sample', 'one', {}, [block('obsolete ' + 'leaf ' * 120)])
        tool_text = 'café ' * 120 + 'endmarker'
        self.store.put('sample', 'one', {}, [
            block(tool_text, at='2026-01-02', tool=True),
            block('seedling', at='2026-01-01'),
        ])

        self.assertEqual(self.store.listing({'q': 'obsolete'})['total'], 0)
        self.assertEqual(self.store.listing({'q': 'endmarker'})['total'], 1)
        markdown = ''.join(self.store.export({'id': 'sample:one'}))
        self.assertNotIn('obsolete', markdown)
        self.assertIn('seedling', markdown)
        self.assertEqual(markdown.count(tool_text), 1)
        self.assertLess(markdown.index('seedling'), markdown.index(tool_text))
