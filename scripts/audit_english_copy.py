"""Guard application copy without rewriting user data or multilingual input aliases.

The reviewed exception catalog contains only input recognition and legacy-data
compatibility literals. Python docstrings/comments are not application copy.
"""
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'scripts/english_input_exceptions.json'
HAN = re.compile(r'[\u3400-\u9fff]')


def remaining_literals():
    found = {}
    for path in sorted((ROOT / 'backend').rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    docstrings.add(id(node.body[0].value))
        values = sorted({node.value for node in ast.walk(tree)
                         if isinstance(node, ast.Constant) and isinstance(node.value, str)
                         and id(node) not in docstrings and HAN.search(node.value)})
        if values:
            found[path.relative_to(ROOT).as_posix()] = values
    return found


def check():
    actual = remaining_literals()
    expected = json.loads(CATALOG.read_text(encoding='utf-8'))
    assert actual == expected, 'Unreviewed Chinese runtime copy: inspect the backend literals (do not blindly update exceptions).'
    for path in (ROOT / 'backend/prompts').rglob('*'):
        if path.is_file():
            assert not HAN.search(path.read_text(encoding='utf-8')), f'Non-English prompt: {path}'
    assert 'in Chinese' not in (ROOT / 'backend/services/aichat/aichat_execution_service.py').read_text()
    print('English backend copy audit passed; multilingual input aliases are preserved.')


if __name__ == '__main__':
    if '--inventory' in sys.argv:
        print(json.dumps(remaining_literals(), ensure_ascii=False, indent=2))
    elif '--snapshot-reviewed-exceptions' in sys.argv:
        CATALOG.write_text(json.dumps(remaining_literals(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    else:
        check()
