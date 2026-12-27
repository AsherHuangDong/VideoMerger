# -*- coding: utf-8 -*-
"""静态门禁：编译全部源码，并扫描未使用的导入。

- 编译失败（语法错误 / 缩进错误）直接非零退出；
- 未使用导入先作为提示列出，不阻断构建。注意：测试可能经
  ``vm.<name>`` 模块属性访问控制器再导出的内核/工具函数，这类导入
  正文没用到也不能删，删前先在 tests/ 里核实引用。
仅用标准库 AST，不引入第三方静态检查依赖。
"""
import ast
import py_compile
import sys
from pathlib import Path

ROOT = Path(r"D:\tools\VideoMerger")
SOURCES = [
    ROOT / "merge_core.py",
    ROOT / "video_merger.py",
    *sorted((ROOT / "merger").glob("*.py")),
]


def unused_imports(src: str) -> list[tuple[str, str]]:
    tree = ast.parse(src)
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                alias = n.asname or n.name.split(".")[0]
                imports[alias] = n.name
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue  # 注解专用导入，AST 不会按名字引用
            for n in node.names:
                if n.name == "*":
                    continue
                alias = n.asname or n.name
                imports[alias] = f"{node.module or ''}.{n.name}"
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    return sorted((alias, full) for alias, full in imports.items() if alias not in used)


def main() -> int:
    failures = 0
    for path in SOURCES:
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            failures += 1
            print(f"!! 编译失败 {path.name}: {exc}")
            continue
        src = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            unused = unused_imports(src)
        except SyntaxError as exc:
            failures += 1
            print(f"!! 解析失败 {path.name}: {exc}")
            continue
        if unused:
            for alias, full in unused:
                print(f"~~ 未使用导入 {path.name}: {alias} ({full})")
    if failures:
        print(f"\n静态门禁失败：{failures} 个文件编译/解析错误")
        return 1
    print("静态门禁通过：源码编译无误，未使用导入见上方提示（如有）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
