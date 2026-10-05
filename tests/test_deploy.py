"""Exercise deployment orchestration without changing the host or contacting Discord."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('render_units', ROOT / 'deploy/render_units.py')
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


def test_rendered_units_use_current_entrypoint_and_explicit_production_environment(tmp_path):
    renderer.render_units(tmp_path, {'APP_NAME': 'custom', 'APP_DIR': '/opt/custom/app',
                                    'APP_USER': 'poster', 'ENV_FILE': '/etc/custom/prod.env'})
    service = (tmp_path / 'custom.service').read_text()
    assert 'ExecStart=/opt/custom/app/.venv/bin/python bot.py' in service
    assert 'python -m alembic upgrade head' in service
    assert 'ExecStartPre=/usr/bin/test ${BOT_ENV} = prod' in service
    assert '--env-file /etc/custom/prod.env' in service
    assert 'Environment=PYTHON_DOTENV_DISABLED=1' in service
    updater = (tmp_path / 'custom-auto-update.service').read_text()
    assert 'Environment=ENV_FILE=/etc/custom/prod.env' in updater
    assert 'Environment=APP_NAME=custom' in updater
    assert all('__APP_' not in file.read_text() for file in tmp_path.iterdir())


def test_render_supports_feature_branch_updates(tmp_path):
    renderer.render_units(tmp_path, {'BRANCH': 'codex/runtime-cleanup-jobright-sessions'})
    updater = (tmp_path / 'job-bot-auto-update.service').read_text()
    assert 'Environment=BRANCH=codex/runtime-cleanup-jobright-sessions' in updater


@pytest.mark.parametrize('settings', [{'APP_DIR': '/opt/with spaces'}, {'APP_NAME': '../escape'}, {'ENV_FILE': 'relative.env'}, {'BRANCH': 'main\nUser=root'}, {'BRANCH': '/main'}])
def test_render_rejects_invalid_unit_values_before_writing(tmp_path, settings):
    with pytest.raises(ValueError):
        renderer.render_units(tmp_path, settings)
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def deployment(tmp_path):
    commands = tmp_path / 'bin'
    commands.mkdir()
    events = tmp_path / 'events.jsonl'
    stub = commands / 'stub'
    stub.write_text('#!' + sys.executable + '\n' + r'''
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['EVENTS'], 'a') as f:
    f.write(json.dumps([name, *args]) + '\n')
scenario = os.environ.get('SCENARIO', '')
if name == 'id':
    print('1000' if scenario == 'nonroot' else '0')
elif name == 'flock':
    sys.exit(1 if scenario == 'locked' else 0)
elif name == 'sudo':
    args = args[args.index('--') + 1:]
    if args[0] == 'git':
        args = args[3:]
        if args[0] == '-c': args = args[2:]
        action = args[0]
        if action == 'status': print('?? untracked.py' if scenario == 'dirty' else '')
        elif action == 'symbolic-ref': print('feature' if scenario == 'branch' else 'main')
        elif action == 'rev-parse':
            print('true' if args[-1] == '--is-inside-work-tree' else
                  'old' if args[-1] == 'HEAD' or scenario in ('same', 'same_inactive') else 'new')
        elif action == 'merge-base': sys.exit(1 if scenario == 'diverged' else 0)
    elif 'pip' in args and scenario == 'pip_failure': sys.exit(1)
elif name == 'systemctl':
    if args[0] == 'show': print('current-invocation')
    elif args[0] == 'is-failed': sys.exit(1 if scenario == 'fresh' else 0)
    elif args[0] == 'reset-failed' and scenario == 'fresh': sys.exit(1)
    elif args[0] == 'start': pathlib.Path(os.environ['EVENTS'] + '.started').touch()
    elif args[0] == 'is-active': sys.exit(1 if scenario == 'same_inactive' and not pathlib.Path(os.environ['EVENTS'] + '.started').exists() else 0)
elif name == 'journalctl':
    assert '_SYSTEMD_INVOCATION_ID=current-invocation' in args
    print('feed_run_started feeds=12')
''')
    stub.chmod(0o755)
    for name in ('id', 'flock', 'sudo', 'python3', 'systemctl', 'journalctl', 'sleep'):
        (commands / name).symlink_to(stub)

    def run(scenario=''):
        env = os.environ | {'PATH': f'{commands}:{os.environ["PATH"]}',
                            'APP_DIR': str(tmp_path / 'app'), 'APP_USER': 'jobbot',
                            'APP_NAME': 'job-bot', 'SERVICE_NAME': 'job-bot.service',
                            'BRANCH': 'main', 'LOCK_FILE': str(tmp_path / 'update.lock'),
                            'EVENTS': str(events), 'SCENARIO': scenario,
                            'READY_TIMEOUT_SECONDS': '0' if scenario == 'not_ready' else '3'}
        result = subprocess.run(['bash', str(ROOT / 'deploy/job-bot-auto-update.sh')],
                                env=env, capture_output=True, text=True, timeout=15)
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        return result, calls
    return run


def test_update_stops_bot_before_code_and_dependency_changes_then_waits_for_polling(deployment):
    result, calls = deployment()
    assert result.returncode == 0, result.stderr
    stop = calls.index(['systemctl', 'stop', 'job-bot.service'])
    merge = next(i for i,c in enumerate(calls) if 'merge' in c)
    install = next(i for i,c in enumerate(calls) if 'pip' in c)
    render = next(i for i,c in enumerate(calls) if c[0] == 'python3')
    reload = calls.index(['systemctl', 'daemon-reload'])
    start = calls.index(['systemctl', 'start', 'job-bot.service'])
    health = next(i for i,c in enumerate(calls) if c[0] == 'journalctl')
    assert stop < merge < install < render < reload < start < health
    assert any('--no-deps' in c and '-e' in c for c in calls)
    assert 'Deployed new' in result.stdout


@pytest.mark.parametrize('scenario', ['nonroot', 'locked', 'dirty', 'branch', 'diverged'])
def test_preflight_failures_do_not_stop_or_change_the_running_bot(deployment, scenario):
    result, calls = deployment(scenario)
    assert result.returncode != 0
    assert not any('stop' in c or 'merge' in c or 'pip' in c for c in calls)


def test_dependency_failure_does_not_restart_with_partial_install(deployment):
    result, calls = deployment('pip_failure')
    assert result.returncode != 0
    assert ['systemctl', 'stop', 'job-bot.service'] in calls
    assert ['systemctl', 'start', 'job-bot.service'] not in calls


def test_same_commit_requires_bot_readiness_not_just_a_running_process(deployment):
    result, calls = deployment('same')
    assert result.returncode == 0, result.stderr
    assert any(c[0] == 'journalctl' for c in calls)
    assert not any('stop' in c or 'pip' in c for c in calls)


def test_no_readiness_marker_fails_deployment(deployment):
    result, _ = deployment('not_ready')
    assert result.returncode != 0
    assert 'did not start polling' in result.stderr
    assert 'Deployed' not in result.stdout


def test_retry_repairs_inactive_service_even_if_git_already_advanced(deployment):
    result, calls = deployment('same_inactive')
    assert result.returncode == 0, result.stderr
    assert any('pip' in c for c in calls)
    assert ['systemctl', 'start', 'job-bot.service'] in calls
    assert 'Deployed old' in result.stdout


def test_first_start_does_not_reset_an_unloaded_unit(deployment):
    result, calls = deployment('fresh')
    assert result.returncode == 0, result.stderr
    assert ['systemctl', 'reset-failed', 'job-bot.service'] not in calls
    assert ['systemctl', 'start', 'job-bot.service'] in calls
