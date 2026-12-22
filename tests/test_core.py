import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skill_manager.core import Manager, ManagerError


def git(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], stderr=subprocess.STDOUT, text=True)


def init_repo(root):
    repo = root / 'origin'
    repo.mkdir()
    git(repo, 'init')
    git(repo, 'config', 'user.email', 'test@example.test')
    git(repo, 'config', 'user.name', 'Test')
    (repo / '.claude-plugin').mkdir()
    (repo / '.claude-plugin/marketplace.json').write_text(json.dumps({'name': 'Display', 'plugins': [{'name': 'plug', 'source': './plug'}]}))
    return repo


def write_skill(repo, directory, name, description='A: useful skill'):
    p = repo / 'plug/skills' / directory
    p.mkdir(parents=True, exist_ok=True)
    declared = f'name: {name}\n' if name is not None else ''
    (p / 'SKILL.md').write_text(f'---\n{declared}description: "{description}"\n---\nInstructions\n')
    (p / 'support.txt').write_text('support')


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = init_repo(self.root)
        self.make_skill('a', 'alpha')
        self.make_skill('b', 'beta')
        self.commit()
        self.m = Manager(self.root / 'agent')
        self.m.add(str(self.repo), name='market', allow_local=True)

    def make_skill(self, directory, name):
        write_skill(self.repo, directory, name)

    def commit(self):
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-m', 'fixture')

    def test_discovery_install_remove(self):
        skills, issues = self.m.discover('market')
        self.assertEqual(issues, [])
        self.assertEqual(skills[0].description, 'A: useful skill')
        self.m.install('market/plug/a')
        self.assertEqual((self.m.skills_dir / 'alpha/support.txt').read_text(), 'support')
        self.assertTrue((self.m.skills_dir / 'alpha').readlink().is_absolute())
        self.assertEqual(self.m.install('market/plug/a'), [])
        self.assertTrue(self.m.installed()[0].managed)
        self.m.remove('alpha')
        self.assertTrue(skills[0].path.exists())

    def test_unmanaged_and_collision(self):
        p = self.m.skills_dir / 'custom/nested'
        p.mkdir(parents=True)
        (p / 'SKILL.md').write_text('---\nname: alpha\ndescription: custom\n---\n')
        with self.assertRaises(ManagerError):
            self.m.install_plugin('market/plug')
        self.assertFalse((self.m.skills_dir / 'beta').exists())
        with self.assertRaises(ManagerError):
            self.m.remove('custom')
        (self.m.skills_dir / 'beta').symlink_to('/nonexistent')
        with self.assertRaises(ManagerError):
            self.m.install('market/plug/b')

    def test_rollback(self):
        original = Path.symlink_to
        calls = []
        def fail(path, target, **kwargs):
            calls.append(path)
            if len(calls) == 2:
                raise OSError('simulated')
            original(path, target, **kwargs)
        with patch.object(Path, 'symlink_to', fail):
            with self.assertRaises(ManagerError):
                self.m.install_plugin('market/plug')
        self.assertEqual(list(self.m.skills_dir.iterdir()), [])

    def test_update_broken_dirty_diverged(self):
        self.m.install('market/plug/a')
        import shutil
        shutil.rmtree(self.repo / 'plug/skills/a')
        self.commit()
        self.assertTrue(any('broken' in x for x in self.m.update('market')))
        self.assertTrue(self.m.installed()[0].managed)
        self.assertTrue(self.m.installed()[0].broken)
        checkout = self.m.marketplaces_dir / 'market'
        (checkout / 'dirty').write_text('x')
        with self.assertRaisesRegex(ManagerError, 'dirty'):
            self.m.update('market')
        (checkout / 'dirty').unlink()
        git(checkout, 'config', 'user.email', 'test@example.test')
        git(checkout, 'config', 'user.name', 'Test')
        (checkout / 'local').write_text('x')
        git(checkout, 'add', '.')
        git(checkout, 'commit', '-m', 'local')
        (self.repo / 'remote').write_text('x')
        self.commit()
        with self.assertRaises(ManagerError):
            self.m.update('market')

    def test_invalid_and_containment(self):
        with self.assertRaises(ManagerError):
            self.m.add(str(self.repo))
        with self.assertRaises(ManagerError):
            self.m.add('https://example.test/x.git', name='../bad')
        manifest = self.m.marketplaces_dir / 'market/.claude-plugin/marketplace.json'
        manifest.write_text(json.dumps({'name': 'x', 'plugins': [{'name': 'bad', 'source': '../escape'}]}))
        with self.assertRaises(ManagerError):
            self.m.discover('market')

    def test_invalid_skill_and_external(self):
        checkout = self.m.marketplaces_dir / 'market'
        (checkout / 'plug/skills/a/SKILL.md').write_text('---\nname: [broken\n---\n')
        manifest = checkout / '.claude-plugin/marketplace.json'
        data = json.loads(manifest.read_text())
        data['plugins'].append({'name': 'external', 'source': {'source': 'github', 'repo': 'x/y'}})
        manifest.write_text(json.dumps(data))
        skills, issues = self.m.discover('market')
        self.assertEqual(len(skills), 1)
        self.assertEqual(len(issues), 2)

    def test_escaping_skill_and_managed_link(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'SKILL.md').write_text('---\nname: escape\ndescription: no\n---\n')
        base = self.m.marketplaces_dir / 'market/plug/skills'
        (base / 'escape').symlink_to(outside, target_is_directory=True)
        # A directly linked SKILL.md must also be rejected by containment.
        (base / 'a/SKILL.md').unlink()
        (base / 'a/SKILL.md').symlink_to(outside / 'SKILL.md')
        skills, issues = self.m.discover('market')
        self.assertTrue(any('escapes' in issue for issue in issues))
        self.assertFalse(any(s.name == 'escape' for s in skills))
        self.m.skills_dir.mkdir()
        (self.m.skills_dir / 'unmanaged').symlink_to(outside)
        self.assertFalse(self.m.installed()[0].managed)
        with self.assertRaises(ManagerError):
            self.m.remove('unmanaged')
        self.assertTrue(outside.exists())

    def test_update_reports_new_collision(self):
        self.m.install_plugin('market/plug')
        self.make_skill('b', 'alpha')
        self.commit()
        issues = self.m.update('market')
        self.assertTrue(any('collision' in issue for issue in issues))
        self.assertTrue((self.m.skills_dir / 'beta').is_symlink())

    def test_plugin_internal_collision(self):
        (self.m.marketplaces_dir / 'market/plug/skills/b/SKILL.md').write_text('---\nname: alpha\ndescription: duplicate\n---\n')
        with self.assertRaises(ManagerError):
            self.m.install_plugin('market/plug')
        self.assertFalse(self.m.skills_dir.exists())


class OpenCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = init_repo(self.root)
        write_skill(self.repo, 'release-tools', 'Git Release')
        write_skill(self.repo, 'quick-start', None)
        self.commit()
        self.m = Manager(self.root / 'agent', 'opencode')
        self.m.add(str(self.repo), name='market', allow_local=True)

    def commit(self):
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-m', 'fixture')

    def test_link_uses_folder_name_and_display_name(self):
        skills, issues = self.m.discover('market')
        self.assertEqual(issues, [])
        by_identity = {s.identity: s for s in skills}
        # OpenCode IDs come from the source folder; frontmatter name is display-only.
        self.assertEqual(by_identity['market/plug/release-tools'].name, 'Git Release')
        self.assertEqual(by_identity['market/plug/release-tools'].link, 'release-tools')
        # A missing frontmatter name falls back to the folder-derived ID.
        self.assertEqual(by_identity['market/plug/quick-start'].name, 'quick-start')
        self.m.install('market/plug/release-tools')
        self.assertTrue((self.m.skills_dir / 'release-tools').is_symlink())
        self.assertEqual((self.m.skills_dir / 'release-tools/support.txt').read_text(), 'support')
        self.assertEqual(self.m.install('market/plug/release-tools'), [])
        self.m.remove('release-tools')

    def test_collisions_use_path_derived_ids(self):
        # A nested grouping directory defines the same ID.
        nested = self.m.skills_dir / 'teams/quick-start'
        nested.mkdir(parents=True)
        (nested / 'SKILL.md').write_text('---\nname: other\ndescription: nested\n---\n')
        with self.assertRaises(ManagerError):
            self.m.install('market/plug/quick-start')
        # A flat markdown file at the source root defines the same ID.
        (self.m.skills_dir / 'release-tools.md').write_text('# flat\n')
        with self.assertRaises(ManagerError):
            self.m.install('market/plug/release-tools')
        # The legacy sibling skill directory is also scanned.
        legacy = self.m.agent_dir / 'skill/quick-start'
        legacy.mkdir(parents=True)
        (legacy / 'SKILL.md').write_text('---\nname: legacy\ndescription: legacy\n---\n')
        with self.assertRaises(ManagerError):
            self.m.install('market/plug/quick-start')

    def test_hidden_and_ignored_directories_do_not_collide(self):
        for directory in ('.git/quick-start', 'node_modules/quick-start'):
            path = self.m.skills_dir / directory
            path.mkdir(parents=True)
            (path / 'SKILL.md').write_text('---\nname: hidden\ndescription: hidden\n---\n')
        self.m.install('market/plug/quick-start')
        self.assertTrue((self.m.skills_dir / 'quick-start').is_symlink())

    def test_plugin_duplicate_folder_ids_refused(self):
        duplicate = self.repo / 'plug/skills/nested/quick-start'
        duplicate.mkdir(parents=True)
        (duplicate / 'SKILL.md').write_text('---\nname: quick-start\ndescription: duplicate folder id\n---\n')
        self.commit()
        self.m.update('market')
        with self.assertRaises(ManagerError):
            self.m.install_plugin('market/plug')
        self.assertFalse((self.m.skills_dir / 'release-tools').exists())

    def test_non_string_name_rejected(self):
        (self.m.marketplaces_dir / 'market/plug/skills/release-tools/SKILL.md').write_text('---\nname: [1]\ndescription: bad name type\n---\n')
        skills, issues = self.m.discover('market')
        self.assertEqual([s.identity for s in skills], ['market/plug/quick-start'])
        self.assertEqual(len(issues), 1)

    def test_default_config_dir(self):
        env = {key: value for key, value in os.environ.items() if key not in ('OPENCODE_CONFIG_DIR', 'XDG_CONFIG_HOME')}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(Manager(agent='opencode').agent_dir, Path.home() / '.config' / 'opencode')
        with patch.dict(os.environ, {**env, 'XDG_CONFIG_HOME': str(self.root / 'xdg')}):
            self.assertEqual(Manager(agent='opencode').agent_dir, self.root / 'xdg' / 'opencode')
        with patch.dict(os.environ, {**env, 'OPENCODE_CONFIG_DIR': str(self.root / 'override')}):
            self.assertEqual(Manager(agent='opencode').agent_dir, self.root / 'override')

    def test_pi_rejects_spaced_names_that_opencode_allows(self):
        write_skill(self.repo, 'spaced', 'Display Name')
        self.commit()
        pi = Manager(self.root / 'pi-agent')
        # Invalid frontmatter is reported at discovery, not at clone time.
        pi.add(str(self.repo), name='pi-market', allow_local=True)
        skills, issues = pi.discover('pi-market')
        self.assertTrue(any('Display Name' in issue for issue in issues))
        self.assertFalse(any(s.name == 'Display Name' for s in skills))


if __name__ == '__main__':
    unittest.main()
