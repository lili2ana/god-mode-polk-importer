"""Check the Lee dispatch contracts without credentials or workflow execution."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / '.github' / 'workflows'
WRITE_SWITCH = "github.event_name == 'workflow_dispatch' && inputs.write == true"


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def step(definition, job, name):
    return next(item for item in definition['jobs'][job]['steps'] if item.get('name') == name)


class LeeWorkflowDryRunTests(unittest.TestCase):
    def test_import_stage_shell_commands_require_write_to_pass_the_flag(self):
        definition = workflow('lee-official-source-import.yml')
        self.assertEqual(definition['on']['workflow_dispatch']['inputs']['write']['default'], 'false')
        job = definition['jobs']['source-verified-only']
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        stages = (
            'Import GovHub CSV as unverified tax observations',
            'Import LeePA monthly valuation data for provenance review',
            'Re-evaluate private staging master evidence',
        )
        with tempfile.TemporaryDirectory() as temp:
            stub = Path(temp) / 'python'
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            stub.chmod(0o700)
            settings = {'PATH': f'{temp}:{os.defpath}', 'RUNNER_TEMP': temp,
                        'REPORT_DATE': '2026-12-01', 'VALUATION_YEAR': '2026', 'CONFIRMED': 'true'}
            for name in stages:
                script = step(definition, 'source-verified-only', name)['run']
                for write in ('false', 'true'):
                    with self.subTest(stage=name, write=write):
                        result = subprocess.run(['bash', '-e', '-c', script],
                                                env={**settings, 'WRITE_MODE': write},
                                                check=True, capture_output=True, text=True)
                        self.assertEqual('--write' in result.stdout.splitlines(), write == 'true')
                if name != stages[-1]:
                    blocked = subprocess.run(['bash', '-e', '-c', script],
                                             env={**settings, 'CONFIRMED': 'false', 'WRITE_MODE': 'true'},
                                             capture_output=True, text=True)
                    self.assertEqual(blocked.returncode, 1)
                    self.assertEqual(blocked.stdout.strip(), 'BLOCKED: source confirmation required')

    def test_automatic_events_cannot_enable_worker_or_fixture_writes(self):
        spatial = workflow('lee-official-spatial-evidence.yml')
        self.assertEqual(spatial['on']['workflow_dispatch']['inputs']['write']['default'], 'false')
        job = spatial['jobs']['ingest']
        self.assertIn(WRITE_SWITCH, job['env']['WRITE_MODE'])
        run = step(spatial, 'ingest', 'Import official archive if needed and compute bounded parcel evidence')['run']
        self.assertIn("if os.environ['WRITE_MODE'] == 'true':\n    cmd.append('--write')", run)
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])

        for filename, flag in (('lee-verified-execution.yml', 'WRITE_MODE'),
                               ('lee-native-sources.yml', 'WRITE_REQUESTED')):
            definition = workflow(filename)
            with self.subTest(filename=filename):
                self.assertEqual(definition['on']['workflow_dispatch']['inputs']['write']['default'], 'false')
                self.assertIn(WRITE_SWITCH, definition['env'][flag])
                self.assertIn("github.ref == 'refs/heads/main'", definition['jobs']['verify']['if'])
                for item in definition['jobs']['verify']['steps']:
                    script = item.get('run', '')
                    if 'run_lee_write_guard_check.py' in script or '_rollback.' in script:
                        self.assertIn(WRITE_SWITCH, item['if'])

    def test_preflight_is_manual_and_separate_from_rollback_runner(self):
        definition = workflow('lee-staging-preflight.yml')
        self.assertEqual(list(definition['on']), ['workflow_dispatch'])
        job = definition['jobs']['preflight']
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        scripts = '\n'.join(item.get('run', '') for item in job['steps'])
        self.assertIn('from check_lee_staging_preflight import main', scripts)
        self.assertNotIn('run_lee_write_guard_check.py', scripts)


if __name__ == '__main__':
    unittest.main()
