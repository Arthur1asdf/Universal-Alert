from pathlib import Path
from types import SimpleNamespace

from scripts import generate_docs


def test_session_changes_include_staged_unstaged_and_new_files(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        output = 'job_bot/database.py\n' if command[1] == 'diff' else 'job_bot/company_sources/companies/new.py\n'
        return SimpleNamespace(returncode=0, stdout=output, stderr='')

    monkeypatch.setattr(generate_docs.subprocess, 'run', run)
    reviews = generate_docs.check_staleness()
    assert any('ARCHITECTURE.md' in review for review in reviews)
    assert any('SOURCES.md' in review for review in reviews)
    assert calls == [
        ['git', 'diff', '--name-only', 'HEAD'],
        ['git', 'ls-files', '--others', '--exclude-standard'],
    ]


def test_hook_checks_latest_commit_including_initial_commit(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout='job_bot/github_feeds.py\n', stderr='')

    monkeypatch.setattr(generate_docs.subprocess, 'run', run)
    assert generate_docs.check_staleness(last_commit=True)
    assert calls == [['git', 'show', '--pretty=format:', '--name-only', 'HEAD']]


def test_generator_writes_only_structure_and_check_mode_never_writes(monkeypatch, tmp_path):
    docs = tmp_path / 'docs'
    docs.mkdir()
    structure = docs / 'STRUCTURE.md'
    structure.write_text('old structure\n')
    guide = docs / 'ARCHITECTURE.md'
    guide.write_text('Keep authored prose.\n')
    monkeypatch.setattr(generate_docs, 'DOCS_DIR', docs)
    monkeypatch.setattr(generate_docs, 'generate_structure', lambda: 'new structure\n')
    monkeypatch.setattr(generate_docs, 'changed_files', lambda **kwargs: set())
    monkeypatch.setattr(generate_docs.subprocess, 'run', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('Must not stage or commit')))
    assert generate_docs.main(['--check']) == 1
    assert structure.read_text() == 'old structure\n'
    assert generate_docs.main([]) == 0
    assert generate_docs.main(['--check']) == 0
    assert structure.read_text() == 'new structure\n'
    assert guide.read_text() == 'Keep authored prose.\n'


def test_file_map_preserves_nested_paths_and_documents_moved_guides(monkeypatch, tmp_path):
    for name in ('job_bot/company_sources/companies/ibm.py', 'docs/CONTRIBUTING.md', '.githooks/post-commit'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('')
    monkeypatch.setattr(generate_docs, 'PROJECT_ROOT', tmp_path)
    result = generate_docs.generate_structure()
    assert '`companies/ibm.py`' in result
    assert '## docs/' in result and '`CONTRIBUTING.md` -- development workflow' in result
    assert '## .githooks/' in result
    assert '## config/' not in result
