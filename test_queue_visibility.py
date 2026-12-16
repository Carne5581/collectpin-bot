"""Offline behavior and cross-repo contract checks; no network or credentials."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).parent
NAMES = {"gazeta_queue_item", "scout_queue_items"}
tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
ns = {}
exec(compile(ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef)
                             and node.name in NAMES], type_ignores=[]), "bot.py", "exec"), ns)
gazeta_queue_item = ns["gazeta_queue_item"]
scout_queue_items = ns["scout_queue_items"]

class QueueAuditTests(unittest.TestCase):
    def test_lifecycle_never_submits_auto_publish_status(self):
        item = {"source": "https://example.test/gta6", "status": "", "note": "Сохранённая заметка"}
        out = gazeta_queue_item(item, True, "надёжный источник", True)
        self.assertEqual(out["status"], "черновик")
        self.assertIn("причина: Lifecycle: нужна редакторская публикация", out["note"])
        self.assertIn("Сохранённая заметка", out["note"])
        self.assertEqual(item["status"], "")

    def test_lifecycle_preserves_actual_editorial_reason(self):
        out = gazeta_queue_item({"note": "издание"}, False, "слух или утечка — только после проверки", True)
        self.assertEqual(out["note"], "причина: слух или утечка — только после проверки · издание")
        self.assertEqual(out["status"], "черновик")

    def test_legacy_backend_is_unchanged(self):
        item = {"note": "издание", "status": ""}
        self.assertEqual(gazeta_queue_item(item, True, "доверенный источник", False),
                         {"note": "издание", "status": "да"})
        self.assertEqual(gazeta_queue_item(item, False, "слух", False), item)

    def test_scanner_marks_collection_as_new_not_reviewed_or_published(self):
        item = {"name": "Находка", "source_url": "https://example.test/point"}
        self.assertEqual(scout_queue_items([item], True), [{**item, "status": "новое"}])
        self.assertNotIn("status", item)
        self.assertEqual(scout_queue_items([item], False), [item])

    def test_workflow_passes_the_backend_into_bot(self):
        yaml = (ROOT / ".github/workflows/run_bot.yml").read_text(encoding="utf-8")
        step = yaml.split("- name: Run Bot", 1)[1].split("- name:", 1)[0]
        self.assertIn("COLLECTPIN_QUEUE_BACKEND: ${{ vars.COLLECTPIN_QUEUE_BACKEND || 'legacy' }}", step)

if __name__ == "__main__":
    unittest.main()
