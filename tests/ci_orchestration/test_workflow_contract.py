"""Offline regression tests for the CI orchestration workflow contract."""
from pathlib import Path
import unittest
import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPOSITORY_ROOT / '.github/workflows/ci-orchestration-self-test.yml'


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


# The workflow quotes "on" explicitly for PyYAML's YAML 1.1 loader.
if __name__ == '__main__':
    unittest.main()
