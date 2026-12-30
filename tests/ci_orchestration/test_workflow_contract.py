"""Offline regression tests for the CI orchestration workflow contract."""
from pathlib import Path
import unittest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / '.github/workflows/ci-orchestration-self-test.yml'


class WorkflowContractTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))

    def test_manual_and_pr_triggers(self):
        triggers = self.workflow['on']
        self.assertIn('workflow_dispatch', triggers)
        self.assertEqual(triggers['pull_request']['branches'], ['audit-recovery-gpt-2026-11-23'])

    def test_read_only_and_no_secret_dependency(self):
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})
        self.assertNotIn('secrets.', WORKFLOW.read_text(encoding='utf-8'))

    def test_regression_really_runs_after_validation(self):
        jobs = self.workflow['jobs']
        self.assertEqual(jobs['regression']['needs'], 'validate')
        commands = '\n'.join(step.get('run', '') for step in jobs['regression']['steps'])
        self.assertIn('python -m unittest discover', commands)
        self.assertIn('test_workflow_contract.py', commands)


# GitHub uses YAML 1.2: preserve the key "on" with PyYAML's YAML 1.1 loader.
# The workflow quotes it explicitly, so safe_load is sufficient here.
if __name__ == '__main__':
    unittest.main()
