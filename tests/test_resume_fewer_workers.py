"""Resuming an interrupted local run with fewer --workers than its retained browser sessions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from modules.generic_inputs import load_jobs
from modules.submit_runner import run_submissions
from modules.submit_state import SubmitRun


class ResumeWithFewerWorkersTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / 'config'
        self.config.mkdir()
        (self.config / 'search.py').write_text('max_applications_per_run = 20\n')
        self.services = {'candidate': {}, 'question_config': {}, 'resume_provider': Mock(return_value={})}
        self.directory = self.root / 'run'

    def saved_run(self, retained_status='pending', sessions=3, unsessioned=2):
        jobs = sum((load_jobs(url=f'https://example.test/job-{i}') for i in range(sessions + unsessioned)), [])
        saved = SubmitRun(self.directory, jobs=jobs, options={
            'config_dir': str(self.config), 'output_dir': str(self.root / 'cache'), 'pause': 'never',
            'max_applications': 20, 'workers': 4, 'browser_backend': 'local', 'set_name': 'fewer-workers'})
        for i, job in enumerate(jobs[:sessions], 1):
            fields = dict(status=retained_status, stage='pending' if retained_status == 'pending' else 'manual_tab',
                          worker_id=f'worker-{i:02d}',
                          worker_session={'backend': 'local', 'worker_id': f'worker-{i:02d}',
                                          'profile_path': str(self.directory / f'chrome-profile-w{i}'),
                                          'debugger_address': f'127.0.0.1:{43100 + i}'})
            if retained_status != 'pending':
                fields.update(tab_handle=f'tab-{i}', manual_tab={'target_id': f'tab-{i}', 'token': f't-{i}'})
            saved.update(job, **fields)
        saved.close()
        return jobs

    @staticmethod
    def driver(address):
        driver = Mock()
        driver.browser_backend = 'local'
        driver.capabilities = {'goog:chromeOptions': {'debuggerAddress': address}}
        driver.current_window_handle = 'tab-' + address
        return driver

    def execute(self, factory, prepare, **options):
        monitor = Mock(); monitor.tabs = {}; monitor.poll.return_value = False
        with patch('direct_apply.browser_factory', side_effect=factory), \
             patch('modules.submit_runner.recover_verification_tabs'):
            return run_submissions(resume_dir=self.directory, config_dir=self.config, services=self.services,
                                   preparer=prepare, tab_monitor_factory=Mock(return_value=monitor), **options)

    def test_pending_only_sessions_are_released_and_run_on_fresh_profiles(self):
        jobs = self.saved_run()
        profiles, visited = [], []
        def factory(profile, *, debugger_address=None, worker_index=None):
            if debugger_address:
                def unavailable():
                    raise ConnectionError('old browser gone')
                return unavailable
            profiles.append(str(profile))
            return lambda: self.driver(f'127.0.0.1:{44000 + worker_index}')
        def prepare(url, **kwargs):
            visited.append(url)
            return {'status': 'blocked', 'blockers': ['synthetic stop'], 'output_dir': str(self.root / 'p'),
                    'resume': {'pdf_sha256': 'synthetic'}}
        result = self.execute(factory, prepare, workers=2)
        self.assertCountEqual(visited, [j['url'] for j in jobs])
        self.assertEqual(result['counts'], {'blocked': 5})
        self.assertTrue(profiles)
        for profile in profiles:
            self.assertIn('chrome-recovery-', profile)
            self.assertNotIn('chrome-profile-w', profile)

    def test_sessions_with_unresolved_submissions_still_require_enough_workers(self):
        self.saved_run(retained_status='awaiting_manual_submit', unsessioned=0)
        factory = Mock(side_effect=AssertionError('no browser before the worker check'))
        with self.assertRaisesRegex(ValueError, r'3 retained browser sessions hold unresolved submissions; resume with --workers 3'):
            self.execute(factory, Mock(), workers=2)
