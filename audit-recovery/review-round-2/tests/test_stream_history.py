import ast
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "preserve_failed_turn_history"
)
NAMESPACE = {}
exec(compile(ast.Module(body=[FUNCTION], type_ignores=[]), str(SOURCE), "exec"), NAMESPACE)
preserve_failed_turn_history = NAMESPACE["preserve_failed_turn_history"]


class PreserveFailedTurnHistoryTests(unittest.TestCase):
    def test_keeps_partial_answer_before_failure_marker(self):
        user = {"role": "user", "content": "Explain this repository"}
        history = [user, {"role": "assistant", "content": "stale answer"}]

        preserve_failed_turn_history(
            history,
            user,
            "Stream interrupted",
            partial_text="The first verified finding is...",
        )

        self.assertEqual(history[0], user)
        self.assertEqual(
            history[1],
            {"role": "assistant", "content": "The first verified finding is..."},
        )
        self.assertEqual(
            history[2],
            {"role": "assistant", "content": "Stream interrupted"},
        )

    def test_does_not_add_empty_partial_answer(self):
        user = {"role": "user", "content": "Hello"}
        history = [user]

        preserve_failed_turn_history(history, user, "Stream interrupted")

        self.assertEqual(
            history,
            [user, {"role": "assistant", "content": "Stream interrupted"}],
        )


if __name__ == "__main__":
    unittest.main()
