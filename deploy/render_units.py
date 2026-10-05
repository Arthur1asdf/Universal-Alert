"""Render the systemd templates for bootstrap and subsequent updates."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re


def render_units(destination: Path, settings: dict[str, str] | None = None) -> None:
    settings = os.environ if settings is None else settings
    app_name = settings.get('APP_NAME', 'job-bot')
    values = {
        'APP_NAME': app_name,
        'APP_DIR': settings.get('APP_DIR', '/opt/job-bot/app'),
        'APP_USER': settings.get('APP_USER', 'jobbot'),
        'ENV_FILE': settings.get('ENV_FILE', '/etc/job-bot/job-bot.env'),
        'BRANCH': settings.get('BRANCH', 'main'),
        'SERVICE_NAME': settings.get('SERVICE_NAME', f'{app_name}.service'),
        'AUTO_UPDATE_SERVICE_NAME': f'{app_name}-auto-update.service',
        'AUTO_UPDATE_TIMER_NAME': f'{app_name}-auto-update.timer',
        'LOCK_FILE': settings.get('LOCK_FILE', f'/run/{app_name}-auto-update.lock'),
    }
    # These values appear in unit directives and executable paths, never secrets.
    for name, value in values.items():
        if name in {'APP_DIR', 'ENV_FILE', 'LOCK_FILE'}:
            pattern = r'/[A-Za-z0-9_./-]+'
        elif name == 'BRANCH':
            pattern = r'[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*'
        else:
            pattern = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
        if not re.fullmatch(pattern, value):
            raise ValueError(f'Unsupported {name}: use a simple name or absolute path without spaces')
    source = Path(__file__).resolve().parent
    rendered = {}
    for template, target in (
        ('job-bot.service', values['SERVICE_NAME']),
        ('job-bot-auto-update.service', values['AUTO_UPDATE_SERVICE_NAME']),
        ('job-bot-auto-update.timer', values['AUTO_UPDATE_TIMER_NAME']),
    ):
        text = (source / template).read_text()
        for name, value in values.items():
            text = text.replace(f'__{name}__', value)
        if re.search(r'__[A-Z_]+__', text):
            raise ValueError(f'Unresolved template variable in {template}')
        rendered[target] = text
    destination.mkdir(parents=True, exist_ok=True)
    for name, text in rendered.items():
        (destination / name).write_text(text)
        (destination / name).chmod(0o644)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=Path('/etc/systemd/system'))
    render_units(parser.parse_args().output_dir)
