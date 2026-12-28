#!/usr/bin/env python3
"""死码扫描器（GLOBAL.md §5 旧代码清零）。

判据只有一条：**标识符在整仓源码里只出现一次**（主码与测试分计）。
测试体是 tools/build_checks.py 的 @check 检查项（2026-12-28 自 build.py
拆出，入口仍是 `build.py --check`），因此「分计」按 @check 装饰器落成：
扫描域 = 全部 `.py` + 全部交付/工具 `.sh`（只写不读的变量）。
上次这里写「+ 工作流」，但 `iter_py` 只扫 `.py` —— 注释吹了牛，代码没兑现
（主人 2026-11-09 打回：`.sh` 里 4 处死变量全漏，包括我自己刚写的 `_awk_rc`）。

报四类：
  ① 未使用的 import（`from __future__` 除外：它由编译器隐式使用）
  ② 定义了但整仓只出现一次的函数
  ③ 模块级常量只赋值、从不被引用
  ④ 只写不读的局部变量（赋值后在该作用域内再未被读）

退出码：发现任一类即 1（接进 build.py --check 与 CI 必须非 0）。
盲区不写在这里，写进 `tools/blindspots.json`（附录 C：机器可读落盘，三类键
`excluded`/`deferred`/`open_questions`，每条 `path`/`why`/`limit`）。
2026-11-16 之前这三条是手写在文件头的人话，正文吹了牛、代码没兑现，也没人验它还准不准；
现在运行结束直接读那份清单打印，清单本身由 `build.py --check` 的 blindspots 项校验。
本工具**不查**的东西（人话摘要，权威版本在 JSON）：
  · 字符串里的动态引用（`getattr` / `globals()[...]` / 拆开拼的名字）
  · 只在 shell 或工作流里被调用的函数
  · 前向引用注解里只出现一次的名字
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

SRC_SUFFIX = {".py"}
# `.evidence` / `.review` 是**取证目录**，不是源码：里面放的是复算脚本与检讨稿，
# 它们的「未使用 import」不是死码，而是为了让人能拷出去单独跑而保留的。
# 2026-11-10 实测：不排除它们，本轮 4 处死码全部来自取证脚本，扫描器把证据当代码罚。
SKIP_DIRS = {".venv", "work", "__pycache__", ".git", "out", "dist", "build", ".evidence", ".review"}
FUTURE_ONLY = {"annotations"}          # from __future__ import annotations


def _skipped(rel: Path, skip: set[str]) -> bool:
    """相对仓根的路径是否落在排除集。

    ★ 2026-12-19 实测：按 `p.parts`（绝对路径）判成员时，CI 检出路径
    `/home/runner/work/<仓>/<仓>/…` 含 `work`，整仓源码被全部跳过——
    `--check` 的 dead_code 在 CI 恒「0 处死码」，本地却报红，两端判据不同源。
    改按 `relative_to(root)` 判：仓根内 `/work/`、`/build/` 仍排除，
    仓根**上面**目录叫什么与扫描无关；含 `/` 的条目（module/system）按
    相对路径前缀生效——单段成员永远匹配不到带斜杠的字符串，那是死条目。
    """
    parts = rel.parts
    if any(part in skip for part in parts):
        return True
    posix = rel.as_posix()
    return any(posix == s or posix.startswith(s + "/") for s in skip if "/" in s)


def _is_check_decorated(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    return any(
        isinstance(decorator, ast.Name) and decorator.id == "check"
        or isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Name) and decorator.func.id == "check"
        for decorator in node.decorator_list
    )


def _check_test_node_ids(tree: ast.AST) -> set[int]:
    """标记 @check / @check(register=False) 函数定义与函数体，不把测试引用计入主码。"""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if _is_check_decorated(node):
            skipped.add(id(node))
            for statement in node.body:
                skipped.update(id(child) for child in ast.walk(statement))
    return skipped


def _check_test_ranges(tree: ast.AST) -> list[tuple[int, int]]:
    """返回测试函数定义行至函数末行，供文本 token 计数排除测试正文。"""
    return [
        (node.lineno, getattr(node, "end_lineno", node.lineno) or node.lineno)
        for node in ast.walk(tree) if _is_check_decorated(node)
    ]

def iter_py(root: Path):
    for p in sorted(root.rglob("*.py")):
        if _skipped(p.relative_to(root), SKIP_DIRS):
            continue
        yield p


def load(path: Path):
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:                     # 解析不了要明说，不许跳过
        print(f"[跳过] {path}: 语法错误 {exc}")
        return None


def ast_name_counts(root: Path) -> dict[str, int]:
    """按 AST 统计主代码出现点；@check 测试函数体独立排除，每个点恰好计 1 次。

    ★★ 2026-11-09 主人打回：上一版把赋值**数了两遍**。
      Python `ast` 里 `FOO = 1` 的赋值目标**本来就是** `ast.Name(id='FOO', ctx=Store())`，
      我在 `ast.Assign` 分支计了一次，`ast.walk` 再走到子节点 `ast.Name` 又计一次 ——
      于是任何「只定义一次、零引用」的常量计数恒 ≥ 2，`③ 零引用常量` 检测率恒为 0%：
      连这个扫描器自己第 27 行的 `SRC_SUFFIX` 都没被扫出来。
      现在只走 `ast.Name`（Store/Load/Del 都在里面），另外补上 def / import 这些
      **不是** Name 节点的定义点，各计 1。
    """
    counts: dict[str, int] = {}
    for path in iter_py(root):
        tree = load(path)
        if tree is None:
            continue
        test_nodes = _check_test_node_ids(tree)
        for node in ast.walk(tree):
            if id(node) in test_nodes:
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                counts[node.name] = counts.get(node.name, 0) + 1
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    if a.name != "*":
                        nm = a.asname or a.name.split(".")[0]
                        counts[nm] = counts.get(nm, 0) + 1
            if isinstance(node, ast.Name):
                counts[node.id] = counts.get(node.id, 0) + 1
            elif isinstance(node, ast.Attribute):
                n = node
                while isinstance(n, ast.Attribute):
                    n = n.value
                if isinstance(n, ast.Name):
                    counts[n.id] = counts.get(n.id, 0) + 1
    return counts


def name_references(tree: ast.AST) -> set[str]:
    """一个文件里所有被读到的名字（含属性链根部与注解）。"""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            n = node
            while isinstance(n, ast.Attribute):
                n = n.value
            if isinstance(n, ast.Name):
                out.add(n.id)
        elif isinstance(node, ast.arg):            # 形参名也算引用（避免误报常量）
            out.add(node.arg)
    return out


def unused_imports(path: Path, tree: ast.AST) -> list[tuple[int, str]]:
    found = []
    imported: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imported[a.asname or a.name.split(".")[0]] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for a in node.names:
                if a.name != "*":
                    imported[a.asname or a.name] = node.lineno
    used = name_references(tree)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for name, lineno in imported.items():
        if name in used or name in FUTURE_ONLY:
            continue
        # 副作用 import 显式豁免：行尾 `# noqa: F401` 与仓内既有惯例同源
        # （build.py 的 run_checks 靠 import build_checks 触发 @check 注册，
        # 模块对象本身从不被引用）。只认行尾这一个标记，不给整行放行。
        if 1 <= lineno <= len(lines) and "noqa: F401" in lines[lineno - 1]:
            continue
        found.append((lineno, name))
    return found


def module_level(tree: ast.AST):
    """模块级函数与常量名。"""
    funcs, consts = [], []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append((node.lineno, node.name))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper():
                    consts.append((node.lineno, tgt.id))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id.isupper():
            consts.append((node.lineno, node.target.id))
    return funcs, consts


def repo_mention_counts(root: Path) -> dict[str, int]:
    """整仓主代码的标识符计数；@check 测试函数体不替主代码背书。"""
    counts: dict[str, int] = {}
    # 函数/常量名在 **f-string 里**是 `Name` 节点，但在普通字符串拼接里会被 _strip_strings 抹掉，
    # 「定义一行 + f-string 里用一次」就会误报成只出现一次。取两者较大值。
    counts_f = repo_mention_counts_raw(root)
    # 上一版这里是 `{k: max(...) for k, v in counts.items()}`，而 counts 此刻还是空字典，
    # 推导式结果恒为 {}，是纯死逻辑（主人 2026-11-09 指出）。直接取并集即可。
    counts = dict(counts_f)
    # 再取 AST 计数：函数名/常量名在 f-string 里是 Name 节点，字符串剥离会把它抹掉。
    counts_a = ast_name_counts(root)
    counts = {k: max(v, counts_a.get(k, 0)) for k, v in counts.items()}
    counts.update({k: v for k, v in counts_a.items() if k not in counts})
    return counts


def repo_mention_counts_raw(root: Path) -> dict[str, int]:
    """文本 token 计数同样排除 @check 测试函数正文，保留装饰器与主代码。"""
    counts: dict[str, int] = {}
    for p in iter_py(root):
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            test_ranges = _check_test_ranges(ast.parse(text))
        except SyntaxError:
            test_ranges = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if any(start <= lineno <= end for start, end in test_ranges):
                continue
            stripped = line.strip()
            if stripped.startswith("#"):
                continue                            # 注释不算引用
            # ★ 2026-11-26 实测漏判：**行尾**注释原来算引用。`def build_vf(...)` 上方那行
            #   `REJECTS = []  # 每次 build_vf 重置` 让 build_vf 计数从 1 变 2，190 行死码
            #   因此长期没被本扫描器发现（外部工具 shrink-anything 一扫描就点出来了）。
            for tok in _tokens(_strip_strings(_strip_comment(stripped))):
                counts[tok] = counts.get(tok, 0) + 1
    workflow_dir = root / ".github" / "workflows"
    if workflow_dir.is_dir():
        workflow_paths = sorted([*workflow_dir.glob("*.yml"), *workflow_dir.glob("*.yaml")])
        for path in workflow_paths:
            try:
                workflow_text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in workflow_text.splitlines():
                code = _strip_comment(line.strip())
                if not code or ("build." not in code and not re.search(r"\\bfrom\\s+build\\s+import\\b", code)):
                    continue
                for token in _tokens(_strip_strings(code)):
                    counts[token] = counts.get(token, 0) + 1
    return counts


def _strip_comment(line: str) -> str:
    """去掉行尾注释（引号外第一个 `#` 起全部丢弃）。`#` 在字符串里不算注释。"""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            continue
        if ch == "#":
            return line[:i]
    return line



def _strip_strings(line: str) -> str:
    """去掉字符串字面量：装饰器注册名、日志文案里出现的名字不算「被引用」。"""
    out, i, n = [], 0, len(line)
    quote = None
    while i < n:
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _tokens(line: str):
    cur, out = "", []
    for ch in line:
        if ch.isalnum() or ch == "_":
            cur += ch
        else:
            if cur:
                out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _local_target_names(target: ast.AST) -> list[ast.Name]:
    """从赋值目标中提取真正的局部名称；属性与下标本身不是局部变量。"""
    if isinstance(target, ast.Name):
        return [target]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for item in target.elts for name in _local_target_names(item)]
    if isinstance(target, ast.Starred):
        return _local_target_names(target.value)
    return []


class _FunctionLocalUses(ast.NodeVisitor):
    """只分析当前函数体，避免把嵌套函数/类的局部变量混进外层作用域。"""

    def __init__(self) -> None:
        self.assigned: dict[str, int] = {}
        self.reads: set[str] = set()
        self.global_names: set[str] = set()
        self.nonlocal_names: set[str] = set()
        self.shadowed: set[str] = set()

    def bind(self, target: ast.AST, lineno: int) -> None:
        for name in _local_target_names(target):
            if name.id in self.global_names or name.id in self.nonlocal_names:
                continue
            self.assigned.setdefault(name.id, lineno)

    def visit_target_exprs(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.visit_target_exprs(item)
            return
        if isinstance(target, ast.Starred):
            self.visit_target_exprs(target.value)
            return
        self.visit(target)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and node.id not in self.shadowed:
            self.reads.add(node.id)

    def _visit_comprehension(self, node: ast.AST, values: tuple[ast.AST, ...]) -> None:
        # Comprehension targets live in their own implicit scope. Preserve
        # outer reads in the first iterable while masking later local bindings.
        previous = set(self.shadowed)
        try:
            generators = node.generators
            for generator in generators:
                self.visit(generator.iter)
                self.shadowed.update(name.id for name in _local_target_names(generator.target))
                for condition in generator.ifs:
                    self.visit(condition)
            for value in values:
                self.visit(value)
        finally:
            self.shadowed = previous

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node, (node.elt,))

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node, (node.key, node.value))

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self.bind(target, node.lineno)
            self.visit_target_exprs(target)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.bind(node.target, node.lineno)
        self.visit_target_exprs(node.target)
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.bind(node.target, node.lineno)
        if isinstance(node.target, ast.Name):
            self.reads.add(node.target.id)
        else:
            self.visit_target_exprs(node.target)
        self.visit(node.value)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.bind(node.target, node.lineno)
        self.visit_target_exprs(node.target)
        self.visit(node.value)

    def visit_For(self, node: ast.For) -> None:
        self.bind(node.target, node.lineno)
        self.visit_target_exprs(node.target)
        self.visit(node.iter)
        for stmt in (*node.body, *node.orelse):
            self.visit(stmt)

    visit_AsyncFor = visit_For

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.bind(item.optional_vars, node.lineno)
                self.visit_target_exprs(item.optional_vars)
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.assigned.setdefault(node.name, node.lineno)
        if node.type is not None:
            self.visit(node.type)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Match(self, node: ast.Match) -> None:
        self.visit(node.subject)
        for case in node.cases:
            pattern = case.pattern
            for part in ast.walk(pattern):
                name = None
                if isinstance(part, ast.MatchAs):
                    name = part.name
                elif isinstance(part, ast.MatchStar):
                    name = part.name
                elif isinstance(part, ast.MatchMapping):
                    name = part.rest
                if name:
                    self.assigned.setdefault(name, pattern.lineno)
            if case.guard is not None:
                self.visit(case.guard)
            for stmt in case.body:
                self.visit(stmt)

    def visit_Global(self, node: ast.Global) -> None:
        self.global_names.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.nonlocal_names.update(node.names)

    def _merge_closure_reads(self, nested: "_FunctionLocalUses") -> None:
        # A nested scope reads an outer local only when the name is not
        # shadowed by a local/parameter or declared global in that scope.
        self.reads.update(nested.reads - set(nested.assigned) - nested.global_names)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Defaults, decorators and annotations execute in the enclosing scope.
        for expr in (*node.decorator_list, *node.args.defaults, *node.args.kw_defaults):
            if expr is not None:
                self.visit(expr)
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            if arg.annotation is not None:
                self.visit(arg.annotation)
        for arg in (node.args.vararg, node.args.kwarg):
            if arg is not None and arg.annotation is not None:
                self.visit(arg.annotation)
        if node.returns is not None:
            self.visit(node.returns)

        nested = _FunctionLocalUses()
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            nested.assigned[arg.arg] = node.lineno
        for arg in (node.args.vararg, node.args.kwarg):
            if arg is not None:
                nested.assigned[arg.arg] = node.lineno
        for stmt in node.body:
            nested.visit(stmt)
        self._merge_closure_reads(nested)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expr in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(expr)
        nested = _FunctionLocalUses()
        for stmt in node.body:
            nested.visit(stmt)
        self._merge_closure_reads(nested)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for expr in (*node.args.defaults, *node.args.kw_defaults):
            if expr is not None:
                self.visit(expr)
        nested = _FunctionLocalUses()
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            nested.assigned[arg.arg] = 0
        for arg in (node.args.vararg, node.args.kwarg):
            if arg is not None:
                nested.assigned[arg.arg] = 0
        nested.visit(node.body)
        self._merge_closure_reads(nested)


def write_only_locals(tree: ast.AST) -> list[tuple[int, str]]:
    """函数内赋值后从未被读的局部名（覆盖常见 Python 赋值语法）。"""
    bad = []
    for fn in [n for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        uses = _FunctionLocalUses()
        for stmt in fn.body:
            uses.visit(stmt)
        for name, lineno in uses.assigned.items():
            if name == "_" or name.startswith("_"):
                continue                            # `_` / `_tmp` 是有意的丢弃
            if name not in uses.reads:
                bad.append((lineno, name))
    return bad


SH_SKIP_DIRS = {".venv", "work", "__pycache__", ".git", "out", "dist", "build", "module/system", ".evidence", ".review"}


def iter_sh(root: Path):
    for p in sorted(root.rglob("*.sh")):
        if _skipped(p.relative_to(root), SH_SKIP_DIRS):
            continue
        yield p


def _logical_statements(code: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """把反斜杠续行拼成逻辑语句，返回 (起始行号, 语句)。"""
    out, buf, start = [], None, 0
    for lineno, line in code:
        if buf is None:
            buf, start = line, lineno
        else:
            buf += " " + line
        if buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1]
            continue
        out.append((start, buf))
        buf = None
    if buf is not None:
        out.append((start, buf))
    return out


def _shell_mask(stmt: str) -> str:
    """引号段与 `$(...)` 换成 X、截断行尾注释——只为把语句切成词，不参与判死。"""
    out, i, n = [], 0, len(stmt)
    while i < n:
        c = stmt[i]
        if c == "$" and i + 1 < n and stmt[i + 1] == "(":
            depth, i = 1, i + 2
            while i < n and depth:
                if stmt[i] == "(":
                    depth += 1
                elif stmt[i] == ")":
                    depth -= 1
                i += 1
            out.append("X")
        elif c in "\"'":
            quote, i = c, i + 1
            while i < n and stmt[i] != quote:
                if stmt[i] == "\\":
                    i += 1
                i += 1
            i += 1
            out.append("X")
        elif c == "#" and (not out or out[-1].isspace()):
            break
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _shell_strip_comments(text: str) -> str | None:
    """移除未引用的行尾注释，保留单/双引号内的美元展开。"""
    out = []
    quote = None
    escaped = False
    comment = False
    for char in text:
        if comment:
            if char == "\n":
                out.append(char)
                comment = False
            continue
        if quote == "'":
            out.append(char)
            if char == "'":
                quote = None
            continue
        if escaped:
            out.append(char)
            escaped = False
            continue
        if quote == '"':
            out.append(char)
            if char == "\\":
                escaped = True
            elif char == '"':
                quote = None
            continue
        if char == "\\":
            out.append(char)
            escaped = True
        elif char in ("'", '"'):
            quote = char
            out.append(char)
        elif char == "#" and (not out or out[-1].isspace() or out[-1] in ";|&()<>"):
            comment = True
        else:
            out.append(char)
    return None if quote is not None or escaped else "".join(out)


def _shell_reads(name: str, body: str) -> bool:
    """识别直接展开、算术上下文、间接展开与 -v/declare 查询。"""
    source = re.sub(r"'[^']*'", "", body, flags=re.S)
    if re.search(r"\$\{" + name + r"(?:[^A-Z0-9_]|$)", source) or re.search(r"\$" + name + r"\b", source):
        return True
    if re.search(r"\$\{!" + name + r"(?:[^A-Z0-9_]|$)", source):
        return True
    for arithmetic in re.findall(r"\$\(\((.*?)\)\)|(?<!\$)\(\((.*?)\)\)", source, re.S):
        expression = arithmetic[0] or arithmetic[1]
        if re.search(r"(?<![A-Z0-9_])" + name + r"(?![A-Z0-9_])", expression):
            return True
    if re.search(r"(?:\[\[|\[)\s*-v\s+['\"]?" + name +
                 r"['\"]?\s*(?:\]\]|\])", source):
        return True
    if re.search(r"\b(?:declare|typeset)\s+(?:-[^\s]+\s+)*" + name + r"\b", source):
        return True
    if re.search(r"\btest\s+-v\s+['\"]?" + name + r"['\"]?(?:\s|$)", source):
        return True
    for expression in re.findall(r"\blet\s+([^;\n]*)", source):
        if re.search(r"(?<![A-Z0-9_])" + name + r"(?![A-Z0-9_])", expression):
            return True
    if re.search(r"\bexport\s+(?:-[^\s]+\s+)*" + name + r"\b", source):
        return True
    return False


def shell_write_only(path: Path) -> list[tuple[int, str]]:
    """`.sh` 里赋值后从未被读取的变量。

    判据刻意保守（宁可漏报不许误报）：
      · 只认**纯赋值语句**：逻辑语句（含反斜杠续行）遮罩引号与 `$(...)` 后
        切词，每词都是 `NAME=...` 才算；出现命令、重定向等非赋值词即整句跳过
        ——那是给子进程的环境变量前缀（`A=1 cmd` 不在本文件作用域里建变量），
        或者本来就是命令。★ 2026-12-19：旧版按行首正则判，把
        `SELFFONT_SCAN_BASE="$TMP" … \\ sh check_garbage.sh` 这类传给子脚本、
        且子脚本确实读取的环境前缀误报成死码（本仓两处实测误报）。
      · 变量名要全大写（`i=` 这种循环变量不管，误报率太高）
      · 直接展开、算术展开、let、test -v、declare/typeset 查询均计作读取
      · nameref、eval、source、here-doc 或未闭合引号触发整文件保守跳过
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    code = []
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        code.append((i, line))
    body = _shell_strip_comments(text)
    if body is None:
        return []
    # ★ 陷阱：变量可能被**从别处 eval 进来的函数**读（sf-scan.sh 的 GUARD_LOG 就是这样）。
    #   本文件字面上不出现 `$GUARD_LOG`，但它把那函数体 eval 进来后就会被读。
    #   删过一次，sf-scan 立刻静默变成零输出 —— 死码扫描器自己造出真 bug。
    #   保守判据：只要文件里出现 `eval`，就不判「只写不读」（宁可漏报）。
    if re.search(r"(?<![A-Za-z0-9_])eval\s", body):
        return []
    if re.search(r"<<-?(?!<)", body):
        return []                            # here-doc 内容的展开/注释语义需完整 shell 解析器
    if re.search(r"(?m)^\s*(?:source|\.)\s|[;&|]\s*(?:source|\.)\s", body):
        return []                            # source 会跨文件读取当前脚本的变量
    if re.search(r"\b(?:declare|typeset|local)\s+-[A-Za-z]*n[A-Za-z]*(?:\s|$)", body):
        return []                            # nameref 可通过别名间接读取任意变量
    bad = []
    for lineno, stmt in _logical_statements(code):
        words = _shell_mask(stmt).split()
        if words and words[0] == "export":
            continue                        # 导出变量可能被子进程读取
        if words and words[0] == "local" and len(words) > 1:
            words = words[1:]
        if not words or any(not re.match(r"[A-Z][A-Z0-9_]*=", w) for w in words):
            continue                        # 含命令词：环境变量前缀或命令，不是本文件的变量
        for word in words:
            name = word.split("=", 1)[0]
            if _shell_reads(name, body):
                continue
            bad.append((lineno, name))
    return bad


def load_blindspots(root: Path) -> dict:
    """读 `tools/blindspots.json`。缺文件或缺类，直接让本轮失败——不许「读不到就跳过」。"""
    path = root / "tools/blindspots.json"
    if not path.is_file():
        print("缺 tools/blindspots.json：盲区必须机器可读落盘（§12）")
        sys.exit(1)
    data = json.loads(path.read_text(encoding="utf-8"))
    for kind in ("excluded", "deferred", "open_questions"):
        if not isinstance(data.get(kind), list):
            print(f"tools/blindspots.json 缺 {kind} 这一类")
            sys.exit(1)
    return data


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    counts = repo_mention_counts(root)
    blindspots = load_blindspots(root)
    total = 0

    print(f"死码扫描  根目录 = {root}")
    print(f"源码文件 = {sum(1 for _ in iter_py(root))} 个 .py")

    for path in iter_py(root):
        tree = load(path)
        if tree is None:
            total += 1
            continue
        rel = path.relative_to(root)

        for lineno, name in unused_imports(path, tree):
            print(f"① 未使用 import      {rel}:{lineno}  {name}")
            total += 1

        funcs, consts = module_level(tree)
        decorated = {n.name for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.decorator_list}
        for lineno, name in funcs:
            if name.startswith("__") or name == "main" or name in decorated:
                continue
            # 判据：出现次数 ≤1，即「只有 def 这一行」。定义+一次调用是 2。
            if counts.get(name, 0) <= 1:
                print(f"② 零调用函数         {rel}:{lineno}  {name}")
                total += 1
        for lineno, name in consts:
            if counts.get(name, 0) <= 1:
                print(f"③ 零引用常量         {rel}:{lineno}  {name}")
                total += 1

        for lineno, name in write_only_locals(tree):
            print(f"④ 只写不读的局部变量 {rel}:{lineno}  {name}")
            total += 1

    # ---- .sh：只写不读的变量 ----
    for path in iter_sh(root):
        for lineno, name in shell_write_only(path):
            print(f"④ 只写不读的局部变量 {path.relative_to(root)}:{lineno}  {name}")
            total += 1

    print()
    print("盲区（权威清单 tools/blindspots.json，由 build.py --check 校验；这些不算通过）：")
    for kind, label in (("excluded", "有意排除"), ("deferred", "延期未审"),
                        ("open_questions", "待答问题")):
        for row in blindspots.get(kind, []):
            print(f"  · [{label}] {row['path']} — {row['limit'][:60]}")
    print()
    if total:
        print(f"合计 {total} 处死码 → 失败")
        return 1
    print("合计 0 处死码 → 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
