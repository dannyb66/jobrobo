"""Use a resume supplied with an input row (jobrobo-monitor tailoring) or generate one.

Rows written by jobrobo-monitor's alerts_sync.py carry:
  resume_pdf          local path of the monitor's tailored two-page PDF
  resume_pdf_sha256   its checksum at sync time
  resume_md           the tailored Markdown (reference text for guided generation)
  resume_quality      the monitor's checks: status ok | short | warn | master-fallback, pages, words

Options (CLI --resume-source / --monitor-resume-look, saved with a submit run):
  resume_source        auto     use the row's resume when usable, else generate (default)
                       monitor  require the row's resume; the job is blocked when it is unusable
                       generate ignore the row's resume (previous behaviour)
  monitor_resume_look  jobrobo  your source DOCX layout: the shared optimizer generates the resume with
                                the monitor's tailoring as a reference for emphasis (default)
                       monitor  upload the monitor's PDF as-is

Fallback chains for a usable row resume:
  jobrobo look: guided generation -> plain generation -> monitor PDF as-is
  monitor look: monitor PDF as-is -> guided generation -> plain generation
With --resume-source monitor, plain generation is not part of the chain.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

SOURCES = ('auto', 'monitor', 'generate')
LOOKS = ('jobrobo', 'monitor')
REFERENCE_CHARS = 12000
MAX_PDF_BYTES = 20_000_000


def row_resume_options(values=None):
    """Resolve the two options from explicit values or the active CLI/run overrides."""
    if values is None:
        from .resume_provider import _overrides
        values = _overrides.get()
    source = values.get('resume_source') or 'auto'
    look = values.get('monitor_resume_look') or 'jobrobo'
    if source not in SOURCES:
        raise ValueError('resume_source must be one of ' + ', '.join(SOURCES))
    if look not in LOOKS:
        raise ValueError('monitor_resume_look must be one of ' + ', '.join(LOOKS))
    return {'resume_source': source, 'monitor_resume_look': look}


def _digest(path):
    from .direct_careers_apply import digest
    return digest(path)


def _pdf_pages_and_text(path):
    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            return len(pdf.pages), '\n'.join(page.extract_text() or '' for page in pdf.pages)
    except ImportError:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return len(reader.pages), '\n'.join(page.extract_text() or '' for page in reader.pages)


def _reference_text(row, pdf_text):
    md = row.get('resume_md')
    text = ''
    if isinstance(md, str) and md:
        path = Path(md).expanduser()
        if path.is_file() and path.stat().st_size < MAX_PDF_BYTES:
            text = re.sub(r'<!--.*?-->', '', path.read_text(encoding='utf-8', errors='replace'), flags=re.S)
    return (text.strip() or pdf_text.strip())[:REFERENCE_CHARS]


def monitor_resume_status(row, candidate=None, expected_pages=2):
    """Decide whether the row's resume can be used. Never raises for a bad row."""
    if not isinstance(row, dict) or not row.get('resume_pdf'):
        return {'usable': False, 'present': False, 'reason': 'no row resume'}
    result = {'usable': False, 'present': True, 'pdf': str(row['resume_pdf'])}
    quality = row.get('resume_quality') if isinstance(row.get('resume_quality'), dict) else {}
    status = quality.get('status')
    if status != 'ok':
        result['reason'] = f'monitor quality status {status!r} (only ok is used)'
        return result
    path = Path(str(row['resume_pdf'])).expanduser()
    if path.suffix.casefold() != '.pdf' or not path.is_file():
        result['reason'] = 'resume_pdf is missing or not a PDF'
        return result
    if not 0 < path.stat().st_size <= MAX_PDF_BYTES:
        result['reason'] = 'resume_pdf is empty or too large'
        return result
    sha = _digest(path)
    expected = row.get('resume_pdf_sha256')
    if expected and expected != sha:
        result['reason'] = 'resume_pdf checksum does not match resume_pdf_sha256'
        return result
    try:
        pages, text = _pdf_pages_and_text(path)
    except Exception as error:
        result['reason'] = f'resume_pdf could not be read ({type(error).__name__})'
        return result
    if pages != expected_pages:
        result['reason'] = f'resume_pdf has {pages} pages; {expected_pages} required'
        return result
    flat = re.sub(r'\s+', ' ', text).casefold()
    if candidate:
        email = str(candidate.get('email') or '').strip().casefold()
        last = str(candidate.get('last_name') or '').strip().casefold()
        if (email and email not in flat.replace(' ', '') and email not in flat) or (last and last not in flat):
            result['reason'] = "resume_pdf does not contain the candidate's name and email"
            return result
    result.update(usable=True, reason=None, path=path, sha256=sha, pages=pages,
                  reference=_reference_text(row, text))
    return result


def monitor_binding(status, root, row):
    """Copy the row's PDF into this job's workspace and bind its exact bytes."""
    from .generic_prepare import fingerprint, stamp
    from .direct_careers_apply import write_json
    directory = Path(root) / 'monitor'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    pdf = directory / 'resume.pdf'
    shutil.copyfile(status['path'], pdf)
    pdf.chmod(0o600)
    sha = _digest(pdf)
    if sha != status['sha256']:
        raise ValueError('Row resume changed while copying')
    job_id = 'monitor-' + fingerprint({'url': row.get('url'), 'sha256': sha})[:24]
    report = directory / 'monitor-resume.json'
    write_json(report, {'source': 'jobrobo-monitor', 'row_id': row.get('id'), 'url': row.get('url'),
                        'original_path': str(status['path']), 'pdf_sha256': sha, 'pages': status['pages'],
                        'monitor_quality': row.get('resume_quality'), 'bound_at': stamp()})
    return {'input_hash': fingerprint({'monitor_pdf': sha}), 'job_id': job_id, 'generated_at': stamp(),
            'format_verification': {'passed': True, 'source': 'jobrobo-monitor', 'pages': status['pages'],
                                    'monitor_quality': row.get('resume_quality')},
            'configuration_sha256': None, 'visual_review_path': str((directory / 'visual-review.json').resolve()),
            'visual_review_required': False, 'source_sha256': {},
            'pdf': str(pdf.resolve()), 'pdf_sha256': sha, 'docx': None, 'docx_sha256': None,
            'report': str(report.resolve()), 'report_sha256': _digest(report)}


def select_resume(row, job, root, *, generate, candidate=None, options=None, expected_pages=2, log=print):
    """Return the resume binding for one job following the configured source, look and fallbacks.

    generate(job, directory, reference) runs the shared optimizer; reference is None for plain
    generation or the monitor's tailored text for guided generation."""
    options = row_resume_options(options or {})
    source, look = options['resume_source'], options['monitor_resume_look']
    root = Path(root)

    def plain():
        return generate(job, root, None)

    if source == 'generate':
        return {**plain(), 'resume_source': 'generated'}
    status = monitor_resume_status(row, candidate, expected_pages)
    if not status['usable']:
        if source == 'monitor':
            raise ValueError('Row resume required (--resume-source monitor) but not usable: ' + status['reason'])
        if status.get('present'):
            log(f"[Resume] Row resume not used ({status['reason']}); generating.")
        return {**plain(), 'resume_source': 'generated'}

    def guided():
        return generate(job, root / 'guided', status['reference'])

    def monitor():
        return monitor_binding(status, root, row)

    steps = {'guided': guided, 'generated': plain, 'monitor': monitor}
    order = (['guided', 'generated', 'monitor'] if look == 'jobrobo' else ['monitor', 'guided', 'generated'])
    if source == 'monitor':
        order = [name for name in order if name != 'generated']
    failures = []
    for position, name in enumerate(order):
        try:
            binding = steps[name]()
        except Exception as error:
            failures.append({'source': name, 'error': f'{type(error).__name__}: {str(error)[:300]}'})
            log(f'[Resume] {name} resume failed ({type(error).__name__}); trying the next source.')
            continue
        label = 'monitor-fallback' if name == 'monitor' and position > 0 else name
        log(f'[Resume] Using {label} resume ({look} look).')
        return {**binding, 'resume_source': label, 'resume_look': look, 'resume_fallbacks': failures}
    raise ValueError('All resume sources failed: ' + json.dumps(failures))


def validation_report(jobs, expected_pages=2):
    """Read-only per-row status for `validate`; the candidate name/email check runs at prepare/submit."""
    rows = []
    for job in jobs:
        status = monitor_resume_status(job, None, expected_pages)
        if status.get('present'):
            rows.append({'id': job.get('id'), 'url': job.get('url'), 'company': job.get('company'),
                         'usable': status['usable'], 'reason': status.get('reason'), 'resume_pdf': status.get('pdf')})
    return {'with_row_resume': len(rows), 'usable': sum(r['usable'] for r in rows), 'rows': rows}
