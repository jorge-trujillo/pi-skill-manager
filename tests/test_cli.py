import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from .test_core import CoreTests, git, init_repo, write_skill
from skill_manager.cli import main, skill_card, installed_card
from types import SimpleNamespace
from skill_manager.core import Manager


class CLITests(CoreTests):
    def invoke(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(['--agent-dir', str(self.m.agent_dir), *args], manager_factory=self.factory)
        self.assertEqual(code, 0, output.getvalue())
        return output.getvalue()

    def factory(self, agent_dir, agent='pi'):
        manager = Manager(agent_dir, agent)
        original = manager.add
        manager.add = lambda url, name=None: original(url, name, allow_local=True)
        return manager

    def test_cli_lifecycle(self):
        self.invoke('marketplace', 'add', str(self.repo), '--name', 'second')
        self.assertIn('Display', self.invoke('marketplace', 'list'))
        self.assertIn('market/plug/a', self.invoke('skills', 'list', 'market'))
        self.invoke('skills', 'install', 'market/plug/a')
        self.invoke('skills', 'install-plugin', 'market/plug')
        self.assertIn('managed', self.invoke('skills', 'installed'))
        self.invoke('skills', 'remove', 'alpha')
        self.invoke('marketplace', 'update', 'market')

    def test_multiline_skill_cards(self):
        output = self.invoke('skills', 'list', 'market')
        self.assertIn('alpha [available]\n  Identity: market/plug/a\n  Description: A: useful skill\n  Source: ', output)
        self.invoke('skills', 'install', 'market/plug/a')
        self.assertIn('alpha [installed]\n', self.invoke('skills', 'list', 'market'))
        output = self.invoke('skills', 'installed')
        self.assertIn('alpha [managed]\n  Target: ', output)
        self.assertIn('\n  Path: ' + str(self.m.skills_dir / 'alpha'), output)

    def test_card_details_and_statuses(self):
        skill = SimpleNamespace(name='example', identity='market/plugin/example',
                                description='First line\nSecond line', path='/source')
        self.assertEqual(skill_card(skill, False),
                         'example [available]\n  Identity: market/plugin/example\n'
                         '  Description: First line\n    Second line')
        # OpenCode cards expose the path-derived ID when it differs from the display name.
        skill = SimpleNamespace(name='Git Release', identity='market/plugin/release-tools',
                                description='Summary', path='/source', link='release-tools')
        self.assertEqual(skill_card(skill, False),
                         'Git Release [available]\n  Identity: market/plugin/release-tools\n'
                         '  ID: release-tools\n  Description: Summary')
        entry = SimpleNamespace(name='example', managed=False, broken=True,
                                target='/missing', path='/skills/example')
        self.assertEqual(installed_card(entry),
                         'example [unmanaged, broken]\n  Target: /missing\n  Path: /skills/example')
        entry.target = None
        self.assertEqual(installed_card(entry),
                         'example [unmanaged, broken]\n  Path: /skills/example')

    def test_public_cli_rejects_local_and_nonterminal(self):
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(['--agent-dir', str(self.m.agent_dir), 'marketplace', 'add', str(self.repo)]), 1)
        self.assertIn('HTTPS or SSH', error.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(['--agent-dir', str(self.m.agent_dir)]), 1)
        self.assertIn('terminal', error.getvalue())


class OpenCodeCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = init_repo(self.root)
        write_skill(self.repo, 'release-tools', 'Git Release')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-m', 'fixture')
        self.agent_dir = self.root / 'agent'

    def invoke(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(['--agent', 'opencode', '--agent-dir', str(self.agent_dir), *args], manager_factory=self.factory)
        self.assertEqual(code, 0, output.getvalue())
        return output.getvalue()

    def factory(self, agent_dir, agent):
        manager = Manager(agent_dir, agent)
        original = manager.add
        manager.add = lambda url, name=None: original(url, name, allow_local=True)
        return manager

    def test_cli_lifecycle(self):
        self.invoke('marketplace', 'add', str(self.repo), '--name', 'market')
        self.assertIn('Display', self.invoke('marketplace', 'list'))
        listing = self.invoke('skills', 'list', 'market')
        self.assertIn('Git Release [available]', listing)
        self.assertIn('Identity: market/plug/release-tools', listing)
        self.assertIn('ID: release-tools', listing)
        installed_output = self.invoke('skills', 'install', 'market/plug/release-tools')
        self.assertIn('Installed: release-tools', installed_output)
        self.assertIn('release-tools [managed]', self.invoke('skills', 'installed'))
        self.invoke('skills', 'remove', 'release-tools')

    def test_opencode_warning(self):
        output = self.invoke('marketplace', 'add', str(self.repo), '--name', 'market')
        output += self.invoke('skills', 'install', 'market/plug/release-tools')
        self.assertIn('opencode reload', output)
        self.assertNotIn('/reload in Pi', output)

    def test_default_agent_is_pi(self):
        write_skill(self.repo, 'quick-start', 'quickstart')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-m', 'second')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--agent-dir', str(self.agent_dir), 'marketplace', 'add', str(self.repo), '--name', 'market'],
                                  manager_factory=self.factory), 0)
            self.assertEqual(main(['--agent-dir', str(self.agent_dir), 'skills', 'install', 'market/plug/quick-start'],
                                  manager_factory=self.factory), 0)
        # The default pi profile links by declared frontmatter name, not folder name.
        self.assertTrue((self.agent_dir / 'skills' / 'quickstart').is_symlink())
        self.assertFalse((self.agent_dir / 'skills' / 'quick-start').exists())


if __name__ == '__main__':
    unittest.main()
