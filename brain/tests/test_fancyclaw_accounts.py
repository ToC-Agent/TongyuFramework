from pathlib import Path
import hashlib
import json
import sqlite3
import tempfile
import unittest

from diagnostics.fancyclaw_accounts import export_accounts
from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.db import Database
from tongyu_brain.platform import init_user_data


class AccountSnapshotTests(unittest.TestCase):
    def test_missing_registry_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            accounts = root / 'accounts'
            accounts.mkdir()
            with self.assertRaises(sqlite3.OperationalError):
                export_accounts(accounts, root / 'snapshot')
            self.assertEqual(list(accounts.iterdir()), [])
            self.assertFalse((root / 'snapshot').exists())

    def test_snapshots_are_read_only_account_isolated_and_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = AccountRegistry(root / 'accounts')
            registry.init()
            accounts = [registry.create(name, 'fixture-password-123') for name in ('alice', 'bob')]
            for a in accounts:
                db = Database(registry.db_path(a['account_id']), account_id=a['account_id'])
                db.init()
                init_user_data(db)
                task = db.create_task(a['username'] + ' message')
                db.task_state(task, 'running')
                db.record('fixture', 'ok', details={'password': 'fixture-sensitive-value'})
            before = {a['account_id']: hashlib.sha256(registry.db_path(a['account_id']).read_bytes()).hexdigest() for a in accounts}
            output = root / 'snapshot'
            manifest = export_accounts(registry.root, output)
            self.assertEqual(len(manifest['accounts']), 2)
            for a in manifest['accounts']:
                raw = (output / a['file']).read_text()
                records = [json.loads(line) for line in raw.splitlines()]
                self.assertEqual({r['account_id'] for r in records}, {a['account_id']})
                self.assertNotIn('fixture-sensitive-value', raw)
                self.assertNotIn('password_hash', raw)
                self.assertEqual(hashlib.sha256(registry.db_path(a['account_id']).read_bytes()).hexdigest(), before[a['account_id']])
                with sqlite3.connect(registry.db_path(a['account_id'])) as c:
                    self.assertEqual(c.execute('SELECT status FROM tasks').fetchone()[0], 'running')
                self.assertEqual(a['sha256'], hashlib.sha256((output / a['file']).read_bytes()).hexdigest())
                self.assertEqual((output / a['file']).stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                export_accounts(registry.root, output)

    def test_unused_accounts_are_reported_without_creating_a_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = AccountRegistry(root / 'accounts')
            registry.init()
            account = registry.create('unused', 'fixture-password-123')
            result = export_accounts(registry.root, root / 'snapshot')
            self.assertFalse(result['accounts'][0]['source_exists'])
            self.assertFalse(registry.db_path(account['account_id']).exists())


if __name__ == '__main__':
    unittest.main()
