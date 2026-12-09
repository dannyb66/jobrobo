"""Row resume (jobrobo-monitor tailoring) selection, fallbacks, flags and optimizer reference."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

import direct_apply
from modules import row_resume
from modules.resume_provider import cli_overrides, override_settings

CANDIDATE = {'first_name': 'Danny', 'last_name': 'Basavaraju', 'email': 'danny@example.com'}


def make_pdf(path, pages=2, lines=('Danny Basavaraju', 'danny@example.com', 'Principal Engineer')):
    writer = canvas.Canvas(str(path), pagesize=letter)
    for page in range(pages):
        for index, line in enumerate(lines):
            writer.drawString(72, 730 - index * 20, f'{line}')
        writer.drawString(72, 100, f'page {page + 1}')
        writer.showPage()
    writer.save()
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RowResumeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pdf = self.root / 'monitor' / 'tailored.pdf'
        self.pdf.parent.mkdir()
        self.sha = make_pdf(self.pdf)
        self.md = self.pdf.with_suffix('.md')
        self.md.write_text('<!-- header -->\n# Danny Basavaraju\n- Led agentic platform work\n')
        self.calls = []
        self.fail = set()

    def row(self, **changes):
        row = {'id': 'jobrobo-monitor:1', 'url': 'https://jobs.example.com/1', 'company': 'Acme', 'title': 'Staff AI Engineer',
               'resume_pdf': str(self.pdf), 'resume_pdf_sha256': self.sha, 'resume_md': str(self.md),
               'resume_quality': {'status': 'ok', 'pages': 2, 'words': 860}}
        row.update(changes)
        return row

    def generate(self, job, directory, reference):
        kind = 'guided' if reference else 'generated'
        self.calls.append((kind, Path(directory), reference))
        if kind in self.fail:
            raise ValueError(kind + ' failed')
        return {'pdf': str(directory) + '/optimized.pdf', 'pdf_sha256': kind, 'job_id': 'url-' + kind, 'docx': 'x.docx'}

    def select(self, row, **options):
        return row_resume.select_resume(row, {'title': 'Staff AI Engineer'}, self.root / 'resume', generate=self.generate,
                                        candidate=CANDIDATE, options=options, log=lambda *_: None)

    # 1
    def test_auto_without_row_resume_generates_plainly(self):
        binding = self.select({'url': 'https://jobs.example.com/1'})
        self.assertEqual(binding['resume_source'], 'generated')
        self.assertEqual([c[0] for c in self.calls], ['generated'])
        self.assertIsNone(self.calls[0][2])

    # 2
    def test_auto_jobrobo_look_guides_generation_in_a_separate_cache_directory(self):
        binding = self.select(self.row())
        self.assertEqual((binding['resume_source'], binding['resume_look']), ('guided', 'jobrobo'))
        kind, directory, reference = self.calls[0]
        self.assertEqual(kind, 'guided')
        self.assertEqual(directory, self.root / 'resume' / 'guided')
        self.assertIn('Led agentic platform work', reference)
        self.assertNotIn('header', reference)

    # 3
    def test_guided_failure_falls_back_to_plain_generation(self):
        self.fail = {'guided'}
        binding = self.select(self.row())
        self.assertEqual(binding['resume_source'], 'generated')
        self.assertEqual([c[0] for c in self.calls], ['guided', 'generated'])
        self.assertEqual(binding['resume_fallbacks'][0]['source'], 'guided')

    # 4
    def test_both_generations_failing_uploads_the_monitor_pdf(self):
        self.fail = {'guided', 'generated'}
        binding = self.select(self.row())
        self.assertEqual(binding['resume_source'], 'monitor-fallback')
        self.assertEqual(binding['pdf_sha256'], self.sha)
        self.assertTrue(Path(binding['pdf']).is_file())
        self.assertNotEqual(Path(binding['pdf']), self.pdf)  # bound copy in the job workspace

    # 5
    def test_monitor_look_uploads_bound_copy_without_generation(self):
        binding = self.select(self.row(), monitor_resume_look='monitor')
        self.assertEqual(binding['resume_source'], 'monitor')
        self.assertEqual(self.calls, [])
        pdf = Path(binding['pdf'])
        self.assertEqual(hashlib.sha256(pdf.read_bytes()).hexdigest(), binding['pdf_sha256'])
        self.assertRegex(binding['job_id'], r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
        self.assertIsNone(binding['docx'])
        report = json.loads(Path(binding['report']).read_text())
        self.assertEqual(report['source'], 'jobrobo-monitor')

    # 6
    def test_unusable_row_resume_falls_back_to_generation(self):
        three = self.root / 'three.pdf'
        cases = {
            'checksum': self.row(resume_pdf_sha256='0' * 64),
            'pages': self.row(resume_pdf=str(three), resume_pdf_sha256=make_pdf(three, pages=3)),
            'short': self.row(resume_quality={'status': 'short'}),
            'master-fallback': self.row(resume_quality={'status': 'master-fallback'}),
            'missing': self.row(resume_pdf=str(self.root / 'nope.pdf')),
            'identity': self.row(resume_pdf=str(self.root / 'other.pdf'),
                                 resume_pdf_sha256=make_pdf(self.root / 'other.pdf', lines=('Someone Else',))),
        }
        for name, row in cases.items():
            with self.subTest(name):
                self.calls.clear()
                binding = self.select(row, monitor_resume_look='monitor')
                self.assertEqual(binding['resume_source'], 'generated')
                self.assertEqual([c[0] for c in self.calls], ['generated'])

    # 7
    def test_required_row_resume_blocks_the_job_when_unusable(self):
        with self.assertRaisesRegex(ValueError, 'quality status'):
            self.select(self.row(resume_quality={'status': 'short'}), resume_source='monitor')
        self.assertEqual(self.calls, [])
        self.fail = {'guided'}
        binding = self.select(self.row(), resume_source='monitor')  # no plain generation in the chain
        self.assertEqual(binding['resume_source'], 'monitor-fallback')
        self.assertEqual([c[0] for c in self.calls], ['guided'])

    # 8
    def test_generate_source_ignores_row_resume(self):
        binding = self.select(self.row(), resume_source='generate')
        self.assertEqual(binding['resume_source'], 'generated')
        self.assertEqual([c[0] for c in self.calls], ['generated'])

    def test_all_sources_failing_raises(self):
        self.fail = {'guided', 'generated'}
        with patch.object(row_resume, 'monitor_binding', side_effect=OSError('gone')):
            with self.assertRaisesRegex(ValueError, 'All resume sources failed'):
                self.select(self.row())
        self.assertEqual([c[0] for c in self.calls], ['guided', 'generated'])

    # 10
    def test_cli_flags_defaults_choices_and_saved_run_overrides(self):
        args = direct_apply.parser().parse_args(['submit', '--urls-file', 'jobs.json'])
        self.assertEqual(cli_overrides(args), {})
        self.assertEqual(row_resume.row_resume_options({}), {'resume_source': 'auto', 'monitor_resume_look': 'jobrobo'})
        args = direct_apply.parser().parse_args(['prepare', '--urls-file', 'jobs.json', '--resume-source', 'monitor',
                                                 '--monitor-resume-look', 'monitor'])
        saved = cli_overrides(args)
        self.assertEqual(saved, {'resume_source': 'monitor', 'monitor_resume_look': 'monitor'})
        with override_settings(json.loads(json.dumps(saved))):  # as persisted in a run and restored on --resume
            self.assertEqual(row_resume.row_resume_options(), saved)
        with self.assertRaises(SystemExit):
            direct_apply.parser().parse_args(['submit', '--urls-file', 'j.json', '--resume-source', 'bogus'])
        with self.assertRaises(ValueError):
            row_resume.row_resume_options({'monitor_resume_look': 'bogus'})

    # 11
    def test_validation_report_lists_rows_with_resumes(self):
        report = row_resume.validation_report([self.row(), self.row(resume_quality={'status': 'short'}), {'url': 'x'}])
        self.assertEqual((report['with_row_resume'], report['usable']), (2, 1))
        self.assertIn('quality status', report['rows'][1]['reason'])


class OptimizerReferenceTest(unittest.TestCase):
    # 9
    def test_prompt_contains_reference_only_when_set(self):
        from modules.ai.resume_optimizer import ResumeOptimizer
        optimizer = ResumeOptimizer.__new__(ResumeOptimizer)
        entries = [{'company': 'Trek Health', 'job_title': 'Principal Engineer', 'bullets': ['Built agents']}]
        plain = optimizer._generate_user_message(entries, 'Staff AI Engineer', 'JD text', [], [])
        self.assertNotIn('Reference tailoring', plain)
        optimizer.reference_tailoring = 'Emphasise agent evaluation'
        guided = optimizer._generate_user_message(entries, 'Staff AI Engineer', 'JD text', [], [])
        self.assertIn('Reference tailoring for emphasis', guided)
        self.assertIn('Emphasise agent evaluation', guided)
        self.assertTrue(guided.startswith(plain))

    def test_keywords_come_from_the_job_description_only(self):
        from tests import test_resume_pipeline as pipeline
        import modules.ai.resume_optimizer as module
        case = pipeline.ResumePipelineTest('test_all_modes_change_only_intended_sections_and_record_reports')
        case.setUp()
        try:
            case.config['reference_tailoring'] = 'REFERENCE-ONLY-TERM'
            seen = []
            original = case.optimizer.extract_keywords
            with patch.object(case.optimizer, 'extract_keywords', side_effect=lambda jd: seen.append(jd) or original(jd)):
                module.run_resume_optimization('Python AWS Kubernetes', str(case.source), 'ref', 'Principal Engineer',
                                               'Test', 'Candidate', 'full', runtime_config_override=dict(case.config))
            self.assertEqual(seen, ['Python AWS Kubernetes'])
            self.assertEqual(case.optimizer.reference_tailoring, 'REFERENCE-ONLY-TERM')
        finally:
            for cleanup in reversed(case._cleanups):
                cleanup[0](*cleanup[1], **cleanup[2])

    def test_resume_cache_key_differs_for_guided_generation(self):
        from modules.generic_prepare import fingerprint
        config = {'optimization_mode': 'full'}
        plain = fingerprint({'engine': 'shared-resume-optimizer-v2', 'config': config})
        guided = fingerprint({'engine': 'shared-resume-optimizer-v2', 'config': {**config, 'reference_tailoring': 'x'}})
        self.assertNotEqual(plain, guided)


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.pdf = self.root / 'tailored.pdf'
        self.sha = make_pdf(self.pdf)
        self.row = {'id': 'jobrobo-monitor:1', 'url': 'https://example.test/job/1', 'company': 'Acme',
                    'resume_pdf': str(self.pdf), 'resume_pdf_sha256': self.sha,
                    'resume_quality': {'status': 'ok', 'pages': 2}}

    def test_provider_passes_reference_into_a_copied_optimizer_config(self):
        from modules import generic_prepare
        seen = []
        def fake(job, root, docx, pdf, config, candidate):
            seen.append((Path(root), dict(config)))
            return {'pdf': 'x.pdf', 'pdf_sha256': 'x', 'job_id': 'url-x', 'docx': None}
        base = {'optimization_mode': 'full', 'expected_page_count': 2}
        with patch.object(generic_prepare, 'generated_resume', side_effect=fake):
            provider = generic_prepare.row_resume_provider('s.docx', 's.pdf', base, CANDIDATE)
            guided = provider({'title': 'T'}, self.root / 'resume', row=self.row)
            plain = provider({'title': 'T'}, self.root / 'resume')
        self.assertEqual((guided['resume_source'], plain['resume_source']), ('guided', 'generated'))
        self.assertEqual(seen[0][0], self.root / 'resume' / 'guided')
        self.assertIn('Danny Basavaraju', seen[0][1]['reference_tailoring'])  # PDF text when no resume_md
        self.assertNotIn('reference_tailoring', seen[1][1])
        self.assertNotIn('reference_tailoring', base)

    def test_provider_snapshots_cli_options(self):
        from modules import generic_prepare
        with override_settings({'resume_source': 'generate', 'monitor_resume_look': 'monitor'}):
            provider = generic_prepare.row_resume_provider('s.docx', 's.pdf', {}, CANDIDATE)
        self.assertEqual(provider.row_options, {'resume_source': 'generate', 'monitor_resume_look': 'monitor'})

    def test_submit_runner_hands_the_input_row_to_the_provider(self):
        from unittest.mock import Mock
        from modules.external_apply import ExternalApplicationResult
        from modules.generic_inputs import load_jobs
        from modules.submit_runner import run_submissions
        config = self.root / 'config'
        config.mkdir()
        (config / 'search.py').write_text('max_applications_per_run = 5\n')
        jobs_file = self.root / 'jobs.json'
        jobs_file.write_text(json.dumps({'jobs': [self.row]}))
        rows = []
        def provider(job, root, *, row=None):
            rows.append(row)
            return {'pdf_sha256': 'synthetic', 'resume_source': 'guided'}
        provider.accepts_row = True
        def prepared(url, **kwargs):
            binding = kwargs['resume_provider']({'description': 'Synthetic'}, Path(kwargs['output_dir']) / 'resume')
            metadata = kwargs['input_metadata']
            kwargs['ledger'].record_aliases(ExternalApplicationResult('applied', url, attempt_id=metadata['attempt_id']),
                                            [url], metadata['role_id'])
            return {'status': 'applied', 'output_dir': str(Path(kwargs['output_dir']) / 'synthetic'),
                    'resume': binding, 'jd_sha256': 'jd'}
        services = {'candidate': {}, 'question_config': {}, 'ledger_path': self.root / 'ledger.json', 'resume_provider': provider}
        result = run_submissions(load_jobs([str(jobs_file)]), run_dir=self.root / 'run', config_dir=config,
                                 output_dir=self.root / 'cache', services=services,
                                 driver_factory=Mock(return_value=Mock()), preparer=prepared)
        self.assertEqual(result['counts'], {'applied': 1})
        self.assertEqual(rows[0]['resume_pdf'], str(self.pdf))
        self.assertEqual(rows[0]['resume_pdf_sha256'], self.sha)


if __name__ == '__main__':
    unittest.main()
