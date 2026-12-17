"""Meridian 子午線 · Colab 研究筆記本結構、語法與隱私邊界契約測試。"""

import ast
import json
import os
import re
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTEBOOK_PATH = os.path.join(ROOT_DIR, "research", "meridian_backtest_colab.ipynb")


def _strip_colab_magics(source_text: str) -> str:
    """移除 Colab / IPython 魔術指令（!shell、%magic）以便使用標準 ast.parse 驗語法。"""
    cleaned = []
    for line in source_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("!") or stripped.startswith("%"):
            indent = line[: len(line) - len(stripped)]
            cleaned.append(f"{indent}pass  # colab magic")
        else:
            cleaned.append(line)
    return "\n".join(cleaned)


class TestResearchNotebookContract(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.path.exists(NOTEBOOK_PATH), f"找不到研究筆記本：{NOTEBOOK_PATH}")
        with open(NOTEBOOK_PATH, "r", encoding="utf-8") as f:
            self.raw_text = f.read()
        self.nb = json.loads(self.raw_text)

    def test_valid_nbformat_4_structure(self):
        self.assertEqual(self.nb.get("nbformat"), 4)
        self.assertIsInstance(self.nb.get("cells"), list)
        self.assertGreaterEqual(len(self.nb["cells"]), 8)

    def test_all_code_cells_pass_ast_parse(self):
        code_cells = [c for c in self.nb["cells"] if c.get("cell_type") == "code"]
        self.assertGreaterEqual(len(code_cells), 6)
        for idx, cell in enumerate(code_cells):
            src = "".join(cell.get("source", []))
            py_src = _strip_colab_magics(src)
            try:
                ast.parse(py_src)
            except SyntaxError as exc:
                self.fail(f"第 {idx + 1} 個程式碼 Cell 語法錯誤：{exc}")

    def test_zero_private_secrets_or_local_paths(self):
        forbidden_patterns = [
            r"Users[/\\]Rick",
            r"C:[/\\]Users",
            r"AIza[0-9A-Za-z_\-]{20,}",
            r"\.sync_url",
            r"trade_journal\.json",
            r"我的20萬實測帳本",
            r"script\.google\.com/macros/s/[A-Za-z0-9_\-]{20,}",
        ]
        for pat in forbidden_patterns:
            self.assertIsNone(
                re.search(pat, self.raw_text, flags=re.IGNORECASE),
                f"研究筆記本出現禁止公開之私密模式：{pat}",
            )


if __name__ == "__main__":
    unittest.main()
