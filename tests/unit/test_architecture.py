"""架构约束测试：用 AST 静态检查分层依赖方向与模块无环（答辩可现场跑）。

依赖规则：
  domain         → 仅标准库 + domain.*
  application    → 仅标准库 + domain.*
  infrastructure → 仅标准库 + domain.*（实现 Port）
  presentation   → 仅标准库 + domain.* + pygame + 同层模块
  main.py        → 组合根，唯一允许装配所有层
"""
from __future__ import annotations

import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LAYERS = ("domain", "application", "infrastructure", "presentation")
ALLOWED = {
    "domain": {"domain"},
    "application": {"application", "domain"},
    "infrastructure": {"infrastructure", "domain"},
    "presentation": {"presentation", "domain"},
}
EXTERNAL_OK = {"presentation": {"pygame"}}


def _project_modules():
    mods: dict[str, str] = {}
    for layer in LAYERS:
        base = os.path.join(ROOT, layer)
        for dirpath, _, files in os.walk(base):
            if "__pycache__" in dirpath:
                continue
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, ROOT).replace("\\", "/")[:-3]
                name = rel.replace("/", ".")
                if name.endswith(".__init__"):
                    name = name[:-9]
                mods[name] = path
    return mods


def _resolve(module: str, node: ast.AST, mods: set[str]) -> set[str]:
    targets: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            targets.add(alias.name)
    elif isinstance(node, ast.ImportFrom):
        if node.level == 0:
            base = node.module or ""
            targets.add(base)
            for alias in node.names:
                targets.add(f"{base}.{alias.name}" if base else alias.name)
        else:
            # 当前模块对应的包（__init__ 已在 mods 中处理为包名本身）
            path = os.path.join(ROOT, *module.split("."))
            is_pkg = os.path.isdir(path)
            pkg = module if is_pkg else module.rsplit(".", 1)[0]
            for _ in range(node.level - 1):
                pkg = pkg.rsplit(".", 1)[0] if "." in pkg else ""
            base = ".".join(x for x in (pkg, node.module or "") if x)
            targets.add(base)
            for alias in node.names:
                targets.add(f"{base}.{alias.name}" if base else alias.name)
    return targets


class ArchitectureTests(unittest.TestCase):
    def test_layered_dependencies_acyclic(self):
        mods = _project_modules()
        mod_names = set(mods.keys())
        edges: dict[str, set[str]] = {m: set() for m in mod_names}
        for module, path in mods.items():
            layer = module.split(".")[0]
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Import, ast.ImportFrom)):
                    continue
                for target in _resolve(module, node, mod_names):
                    if not target:
                        continue
                    top = target.split(".")[0]
                    if top in LAYERS:
                        self.assertIn(top, ALLOWED[layer],
                                      f"{module} 违反分层：不允许依赖 {target}")
                        # 记录模块级依赖边（只记录存在的模块）
                        matched = {m for m in mod_names
                                   if target == m or target.startswith(m + ".")
                                   or m.startswith(target + ".")}
                        for m in matched:
                            if m != module:
                                edges[module].add(m)
                    elif top not in EXTERNAL_OK.get(layer, set()):
                        # 第三方库：domain/application/infrastructure 必须零依赖
                        self.assertIn(top, ("__future__", "typing", "math", "random",
                                            "time", "heapq", "collections", "dataclasses",
                                            "enum", "os", "sys", "io", "wave", "struct",
                                            "datetime", "platform", "statistics", "re",
                                            "functools", "itertools", "copy", "json",
                                            "ctypes"),
                                      f"{module} 引入了非标准库依赖 {target}")

        # DFS 检查模块级循环依赖
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {m: WHITE for m in mod_names}

        def dfs(u: str, stack: list[str]) -> None:
            color[u] = GRAY
            for v in edges.get(u, ()):
                if color.get(v) == GRAY:
                    cyc = " -> ".join(stack[stack.index(v):] + [v]) if v in stack else f"{u}->{v}"
                    raise AssertionError(f"发现循环依赖: {cyc}")
                if color.get(v) == WHITE:
                    dfs(v, stack + [v])
            color[u] = BLACK

        for m in mod_names:
            if color[m] == WHITE:
                dfs(m, [m])

    def test_domain_has_no_framework_imports(self):
        for module, path in _project_modules().items():
            if not module.startswith("domain."):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn("import pygame", src, f"{module} 不应依赖 pygame")
            self.assertNotIn("from presentation", src)
            self.assertNotIn("from infrastructure", src)
            self.assertNotIn("from application", src)


if __name__ == "__main__":
    unittest.main()
