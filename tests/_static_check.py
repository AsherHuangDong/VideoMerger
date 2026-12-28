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


# 控制台工具直调子进程必须带 creationflags=CREATE_NO_WINDOW，避免打包成 windowed
# exe 后闪黑框；explorer/open/xdg-open 是 GUI 程序，不需要 flag。
CONSOLE_BINS = ("ffmpeg", "ffprobe", "schtasks", "taskkill", "pwsh", "powershell")
GUI_BINS = ("explorer", "open", "xdg-open", "start")
_SUBPROCESS_CALLS = {"run", "Popen", "call", "check_output"}


def _subprocess_target(node: ast.Call) -> str | None:
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.List) and first.elts:
        elt = first.elts[0]
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            return Path(elt.value).name.lower()
    if isinstance(first, ast.Name):
        return first.id.lower()
    return None


def subprocess_flag_issues(src: str) -> list[str]:
    """返回未带 creationflags 的控制台子进程调用目标名（泛变量不判定，避免误报）。"""
    tree = ast.parse(src)
    issues: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess" and func.attr in _SUBPROCESS_CALLS):
            continue
        target = _subprocess_target(node)
        if not target or any(g in target for g in GUI_BINS):
            continue
        if not any(c in target for c in CONSOLE_BINS):
            continue
        if not any(k.arg == "creationflags" for k in node.keywords):
            issues.append(target)
    return issues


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
        for target in subprocess_flag_issues(src):
            failures += 1
            print(f"!! 控制台子进程未带 creationflags: {path.name} -> {target}")
    if failures:
        print(f"\n静态门禁失败：{failures} 个文件编译/解析错误")
        return 1
    print("静态门禁通过：源码编译无误，未使用导入见上方提示（如有）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
