"""Clera / getclera.com exclusion for direct_apply.py and the LinkedIn agency gate."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from modules.agency_filter import agency_by_name, direct_apply_exclusion
from modules.external_apply import ExternalApplicationResult
from modules.generic_inputs import load_jobs
from modules.submit_runner import run_submissions

CLERA_HOSTED = 'https://www.getclera.com/jobs/fig/founding-engineer--p57ax7illo01?sid=6108iu9k'


class DirectApplyExclusionTests(TestCase):
    def test_exclusion_reasons(self):
        self.assertIn('exclusion list', direct_apply_exclusion('Clera', 'https://jobs.ashbyhq.com/Clera/1'))
        self.assertIn('getclera.com', direct_apply_exclusion('fig', CLERA_HOSTED))
        self.assertIn('getclera.com', direct_apply_exclusion(None, 'https://jobs.getclera.com/x'))
        self.assertIn("board 'Clera'", direct_apply_exclusion(None, 'https://jobs.ashbyhq.com/Clera/abc'))
        for company, url in [('Fig', 'https://jobs.ashbyhq.com/fig/1'), ('Clear Street', 'https://jobs.lever.co/clearstreet/1'),
                             (None, 'https://notgetclera.com/jobs/1'), ('Monaco', 'https://jobs.ashbyhq.com/monaco/1')]:
            self.assertIsNone(direct_apply_exclusion(company, url), (company, url))
        self.assertIn('aggregator', agency_by_name('Clera, Inc.'))

    def test_load_jobs_blocks_excluded_rows_and_submit_never_prepares_them(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            jobs_file = root / 'jobs.json'
            jobs_file.write_text(json.dumps({'jobs': [
                {'url': 'https://jobs.ashbyhq.com/Clera/d46e07e2', 'company': 'Clera', 'title': 'MTS'},
                {'url': CLERA_HOSTED, 'company': 'fig', 'title': 'Founding Engineer'},
                {'url': 'https://jobs.ashbyhq.com/monaco/1', 'company': 'Monaco', 'title': 'FDE'}]}))
            jobs = load_jobs([str(jobs_file)])
            blocked = {j['company']: j['admission_blockers'] for j in jobs}
            self.assertTrue(blocked['Clera'][0].startswith('excluded_company: '))
            self.assertTrue(blocked['fig'][0].startswith('excluded_company: '))
            self.assertEqual(blocked['Monaco'], [])

            config = root / 'config'
            config.mkdir()
            (config / 'search.py').write_text('max_applications_per_run = 5\n')
            visited = []
            def prepared(url, **kwargs):
                visited.append(url)
                metadata = kwargs['input_metadata']
                kwargs['ledger'].record_aliases(ExternalApplicationResult('applied', url, attempt_id=metadata['attempt_id']),
                                                [url], metadata['role_id'])
                return {'status': 'applied', 'output_dir': str(root / 'p'), 'resume': {'pdf_sha256': 's'}, 'jd_sha256': 'j'}
            services = {'candidate': {}, 'question_config': {}, 'ledger_path': root / 'ledger.json',
                        'resume_provider': Mock(return_value={})}
            result = run_submissions(jobs, run_dir=root / 'run', config_dir=config, output_dir=root / 'cache',
                                     services=services, driver_factory=Mock(return_value=Mock()), preparer=prepared)
            self.assertEqual(visited, ['https://jobs.ashbyhq.com/monaco/1'])
            self.assertEqual(result['counts'], {'applied': 1, 'blocked': 2})

    def test_resumed_run_saved_before_the_exclusion_blocks_excluded_jobs(self):
        from modules.submit_state import SubmitRun
        with TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'config'
            config.mkdir()
            (config / 'search.py').write_text('max_applications_per_run = 5\n')
            jobs = load_jobs(url='https://jobs.ashbyhq.com/Clera/d46e07e2') + load_jobs(url='https://jobs.ashbyhq.com/monaco/1')
            for job in jobs:
                job['admission_blockers'] = []  # as saved by a run created before the exclusion
            directory = root / 'run'
            saved = SubmitRun(directory, jobs=jobs, options={'config_dir': str(config), 'output_dir': str(root / 'cache'),
                              'pause': 'never', 'max_applications': 5, 'workers': 1, 'browser_backend': 'local',
                              'set_name': 'resume-exclusion'})
            saved.close()
            visited = []
            def prepared(url, **kwargs):
                visited.append(url)
                metadata = kwargs['input_metadata']
                kwargs['ledger'].record_aliases(ExternalApplicationResult('applied', url, attempt_id=metadata['attempt_id']),
                                                [url], metadata['role_id'])
                return {'status': 'applied', 'output_dir': str(root / 'p'), 'resume': {'pdf_sha256': 's'}, 'jd_sha256': 'j'}
            services = {'candidate': {}, 'question_config': {}, 'ledger_path': root / 'ledger.json',
                        'resume_provider': Mock(return_value={})}
            result = run_submissions(resume_dir=directory, config_dir=config, services=services,
                                     driver_factory=Mock(return_value=Mock()), preparer=prepared)
            self.assertEqual(visited, ['https://jobs.ashbyhq.com/monaco/1'])
            self.assertEqual(result['counts'], {'applied': 1, 'blocked': 1})
