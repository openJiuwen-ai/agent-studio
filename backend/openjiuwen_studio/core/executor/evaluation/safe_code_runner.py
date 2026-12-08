# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
Sandboxed execution helper for user-supplied evaluation code (agent-studio:F-004).

用户提交的 grader / 自定义指标代码不再允许在后端进程内直接 ``exec``：

1. 先用 AST 白名单校验，只允许纯计算节点（``import`` 仅限受限白名单模块
   ``json``/``re``/``math``/``statistics``/``datetime``/``ast``，只允许访问其公共
   成员；禁止越界属性访问、危险内置调用、类定义等；允许 ``try``/``except``）；
2. 校验通过后，在隔离子进程（``python -I``）中以受限 builtins 执行，
   并施加 CPU / 内存 / 文件写入 / 超时限制，防止资源耗尽。

子进程与后端进程完全隔离，无法访问后端的对象、数据库连接与环境变量，
即使白名单被绕过，影响也被限制在一次性子进程内。
"""
import ast
import json
import os
import subprocess
import sys
from typing import Any, Dict, List, Tuple

# 用户代码长度上限（字符数）
MAX_CODE_LENGTH = 20000
# 子进程执行超时（秒）
SUBPROCESS_TIMEOUT_SECONDS = 10
# 子进程资源限制
_CPU_LIMIT_SECONDS = 5
_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
_FILE_SIZE_LIMIT_BYTES = 1024 * 1024


class UnsafeUserCodeError(ValueError):
    """用户代码包含白名单之外的语法结构时抛出。"""


# ---------------------------------------------------------------------------
# AST 白名单
# ---------------------------------------------------------------------------

_ALLOWED_CALLABLE_NAMES = frozenset({
    "len", "range", "sum", "min", "max", "abs", "round", "sorted",
    "float", "int", "str", "bool", "enumerate", "zip", "list", "dict",
    "set", "tuple", "isinstance", "reversed", "any", "all",
})

# import 白名单（agent-studio:F-004 审查修复：产品自带模板使用 json/re/ast 等标准库做解析，
# 仅放行这些纯计算标准库，子进程中以受限 __import__ 兜底）
_ALLOWED_IMPORT_MODULES = frozenset({"json", "re", "math", "statistics", "datetime", "ast"})

_ALLOWED_METHOD_NAMES = frozenset({
    "get", "keys", "values", "items", "pop", "copy", "update", "setdefault",
    "append", "extend", "insert", "remove", "count", "index", "sort", "reverse",
    "split", "rsplit", "strip", "lstrip", "rstrip", "join", "startswith",
    "endswith", "replace", "lower", "upper", "title", "capitalize", "casefold",
    "find", "rfind", "isdigit", "isalpha", "isalnum", "isspace",
    "partition", "rpartition", "zfill", "ljust", "rjust", "center", "encode",
    "union", "difference", "intersection", "add", "discard",
})

_ALLOWED_OPERATOR_NODES = (
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.USub, ast.UAdd, ast.Not,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
    ast.Is, ast.IsNot, ast.In, ast.NotIn,
    ast.And, ast.Or,
)

_ALLOWED_STRUCTURAL_NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg,
    ast.Return, ast.Assign, ast.AugAssign, ast.AnnAssign,
    ast.Expr, ast.If, ast.For, ast.Pass, ast.Break, ast.Continue,
    ast.Name, ast.Load, ast.Store, ast.Constant,
    ast.List, ast.Tuple, ast.Set, ast.Dict,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare,
    ast.Call, ast.Attribute, ast.Subscript, ast.Slice,
    ast.IfExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    ast.comprehension, ast.keyword, ast.Starred,
    ast.JoinedStr, ast.FormattedValue, ast.Lambda,
    ast.expr_context,
    # agent-studio:F-004 审查修复：允许受限白名单模块 import 与 try/except（产品自带模板需要）
    ast.Import, ast.ImportFrom, ast.alias,
    ast.Try, ast.ExceptHandler,
)

# 白名单模块允许访问的公共成员（json.loads / re.sub / ast.parse 等）
_ALLOWED_MODULE_MEMBER_NAMES = frozenset({
    # json
    "loads", "dumps", "load", "dump",
    # re
    "sub", "subn", "findall", "finditer", "search", "match", "fullmatch",
    "split", "escape", "compile",
    "MULTILINE", "DOTALL", "IGNORECASE", "ASCII", "VERBOSE",
    # ast
    "parse", "literal_eval",
    # math
    "sqrt", "floor", "ceil", "pow", "log", "log2", "log10", "exp", "fabs",
    "trunc", "isnan", "isinf", "isfinite", "pi", "e", "inf",
    # statistics
    "mean", "median", "mode", "stdev", "variance", "pstdev", "pvariance",
    "geometric_mean", "harmonic_mean",
    # datetime
    "datetime", "date", "time", "timedelta", "timezone", "tzinfo",
    "now", "today", "fromtimestamp", "fromisoformat", "strftime", "strptime",
    "isoformat", "timestamp", "utcnow", "MINYEAR", "MAXYEAR",
})


def _validate_import(node: "ast.Import | ast.ImportFrom") -> None:
    """校验 import 语句：模块限定白名单，from-import 仅允许公共符号。"""
    if isinstance(node, ast.Import):
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root not in _ALLOWED_IMPORT_MODULES:
                raise UnsafeUserCodeError(f"Disallowed import in user code: {alias.name}")
        return
    # ImportFrom
    if node.level or not node.module:
        raise UnsafeUserCodeError("Relative imports are not allowed in user code")
    if node.module.split(".")[0] not in _ALLOWED_IMPORT_MODULES:
        raise UnsafeUserCodeError(f"Disallowed import in user code: {node.module}")
    for alias in node.names:
        if alias.name == "*" or alias.name.startswith("_"):
            raise UnsafeUserCodeError(f"Disallowed import symbol in user code: {alias.name}")


def _collect_import_bindings(node: ast.AST) -> Tuple[set, set]:
    """收集 import 绑定名：(模块别名集合, from-import 符号名集合)。"""
    imported_modules: set = set()
    imported_symbols: set = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Import):
            for alias in child.names:
                imported_modules.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(child, ast.ImportFrom):
            for alias in child.names:
                imported_symbols.add(alias.asname or alias.name)
    return imported_modules, imported_symbols


def _validate_node(node: ast.AST) -> None:
    """递归校验 AST 节点是否全部位于白名单内。"""
    # 先单独收集 import 绑定，用于放行对白名单模块成员（json.loads 等）的访问
    imported_modules, imported_symbols = _collect_import_bindings(node)
    imported_names = imported_modules | imported_symbols
    for child in ast.walk(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            _validate_import(child)
            continue
        if not isinstance(child, _ALLOWED_STRUCTURAL_NODES + _ALLOWED_OPERATOR_NODES):
            raise UnsafeUserCodeError(
                f"Disallowed syntax element in user code: {type(child).__name__}"
            )
        if isinstance(child, ast.Name) and child.id.startswith("_"):
            raise UnsafeUserCodeError(
                f"Disallowed name in user code: {child.id}"
            )
        if isinstance(child, ast.Attribute):
            attr = child.attr
            if attr.startswith("_"):
                raise UnsafeUserCodeError(
                    f"Disallowed attribute access in user code: .{attr}"
                )
            if isinstance(child.value, ast.Name) and child.value.id in imported_names:
                # 白名单模块/符号的成员访问（json.loads、re.sub、ast.parse 等）
                if attr not in _ALLOWED_MODULE_MEMBER_NAMES:
                    raise UnsafeUserCodeError(
                        f"Disallowed module member access in user code: .{attr}"
                    )
            elif attr not in _ALLOWED_METHOD_NAMES:
                raise UnsafeUserCodeError(
                    f"Disallowed attribute access in user code: .{attr}"
                )
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                if func.id in imported_symbols:
                    # from-import 导入的白名单符号（from json import loads）
                    continue
                if func.id.startswith("_") or func.id not in _ALLOWED_CALLABLE_NAMES:
                    raise UnsafeUserCodeError(
                        f"Disallowed function call in user code: {func.id}()"
                    )
            elif isinstance(func, ast.Attribute):
                if func.attr.startswith("_"):
                    raise UnsafeUserCodeError(
                        f"Disallowed method call in user code: .{func.attr}()"
                    )
                if isinstance(func.value, ast.Name) and func.value.id in imported_names:
                    if func.attr not in _ALLOWED_MODULE_MEMBER_NAMES:
                        raise UnsafeUserCodeError(
                            f"Disallowed module member call in user code: .{func.attr}()"
                        )
                elif func.attr not in _ALLOWED_METHOD_NAMES:
                    raise UnsafeUserCodeError(
                        f"Disallowed method call in user code: .{func.attr}()"
                    )
            else:
                raise UnsafeUserCodeError("Only direct function or method calls are allowed")
        if isinstance(child, ast.keyword) and child.arg and child.arg.startswith("_"):
            raise UnsafeUserCodeError(
                f"Disallowed keyword argument in user code: {child.arg}"
            )


def validate_user_code(code: Any, context: str = "<user_code>") -> ast.Module:
    """校验用户代码：类型 / 长度 / 语法 / AST 白名单。校验失败抛出异常。"""
    if not isinstance(code, str) or not code.strip():
        raise UnsafeUserCodeError("No code provided")
    if len(code) > MAX_CODE_LENGTH:
        raise UnsafeUserCodeError(
            f"User code too large: {len(code)} > {MAX_CODE_LENGTH} characters"
        )
    try:
        tree = ast.parse(code, filename=context)
    except SyntaxError as exc:
        raise UnsafeUserCodeError(f"Syntax error in user code: {exc}") from exc
    _validate_node(tree)
    return tree


# ---------------------------------------------------------------------------
# 隔离子进程执行
# ---------------------------------------------------------------------------

# 子进程引导脚本：以受限 builtins 执行已通过 AST 白名单校验的代码，
# 通过 stdin 接收 JSON 载荷，stdout 输出 JSON 结果。
_CHILD_BOOTSTRAP = r'''
import json, sys
import ast as _ast_module
import math as _math_module
import re as _re_module
import statistics as _statistics_module
import datetime as _datetime_module

# agent-studio 审查修复：资源限制在子进程引导脚本内自行施加，不再依赖父进程
# preexec_fn（多线程进程中 fork+preexec_fn 存在死锁风险）
try:
    import resource as _resource
    for _lim_type, _lim_value in (
        (_resource.RLIMIT_CPU, __CPU_LIMIT__),
        (_resource.RLIMIT_AS, __MEM_LIMIT__),
        (_resource.RLIMIT_FSIZE, __FSIZE_LIMIT__),
    ):
        try:
            _resource.setrlimit(_lim_type, (_lim_value, _lim_value))
        except (OSError, ValueError):
            pass
except ImportError:
    pass  # 非 POSIX 平台（如 Windows）无 resource 模块，交由超时兜底

# agent-studio:F-004 审查修复：与父进程 AST 白名单一致的受限模块表，
# 供用户代码中的 import 语句（经受限 __import__）使用
_ALLOWED_IMPORTS = {
    "json": json, "re": _re_module, "math": _math_module,
    "statistics": _statistics_module, "datetime": _datetime_module,
    "ast": _ast_module,
}

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name).split(".")[0]
    if root in _ALLOWED_IMPORTS:
        return _ALLOWED_IMPORTS[root]
    raise ImportError("module '%s' is not allowed in user code" % name)

_SAFE_BUILTINS = {
    "len": len, "range": range, "sum": sum, "min": min, "max": max, "abs": abs,
    "round": round, "sorted": sorted, "float": float, "int": int, "str": str,
    "bool": bool, "enumerate": enumerate, "zip": zip, "list": list, "dict": dict,
    "set": set, "tuple": tuple, "isinstance": isinstance, "reversed": reversed,
    "any": any, "all": all,
    # 产品模板 try/except 需要的常用异常类
    "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
    "KeyError": KeyError, "IndexError": IndexError, "AttributeError": AttributeError,
    "LookupError": LookupError, "ArithmeticError": ArithmeticError,
    "ZeroDivisionError": ZeroDivisionError, "RuntimeError": RuntimeError,
    "NameError": NameError, "StopIteration": StopIteration,
    "OverflowError": OverflowError, "SyntaxError": SyntaxError,
    "OSError": OSError, "UnicodeDecodeError": UnicodeDecodeError,
    "__import__": _safe_import,
}

def _fail(message):
    json.dump({"ok": False, "error": message}, sys.stdout, default=str)

def _main():
    try:
        payload = json.loads(sys.stdin.read())
    except Exception as exc:
        _fail("Invalid payload: %s" % exc)
        return
    code = payload.get("code", "")
    fn_name = payload.get("function", "")
    args = payload.get("args", [])
    namespace = {"__builtins__": _SAFE_BUILTINS}
    try:
        exec(compile(code, "<user_code>", "exec"), namespace)  # nosec B102 - 父进程已做 AST 白名单校验，且在隔离子进程中执行
    except BaseException as exc:
        _fail("%s: %s" % (type(exc).__name__, exc))
        return
    fn = namespace.get(fn_name)
    if not callable(fn):
        _fail("Function '%s' not found or not callable" % fn_name)
        return
    try:
        value = fn(*args)
        json.dump({"ok": True, "value": value}, sys.stdout, default=str)
    except BaseException as exc:
        _fail("%s: %s" % (type(exc).__name__, exc))

_main()
'''

# 把占位符替换为实际限制值（子进程引导脚本内施加 POSIX 资源限制）
_CHILD_BOOTSTRAP = (
    _CHILD_BOOTSTRAP
    .replace("__CPU_LIMIT__", str(_CPU_LIMIT_SECONDS))
    .replace("__MEM_LIMIT__", str(_MEMORY_LIMIT_BYTES))
    .replace("__FSIZE_LIMIT__", str(_FILE_SIZE_LIMIT_BYTES))
)


# agent-studio 审查修复：子进程仅携带最小环境变量，不再继承后端进程完整环境
# （PATH 与基础系统目录），防止环境变量泄漏进入隔离子进程
def _minimal_child_env() -> Dict[str, str]:
    """为隔离子进程构建最小环境变量白名单。"""
    allowed_keys = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")
    return {key: os.environ[key] for key in allowed_keys if key in os.environ}


def run_user_function(
    code: Any,
    function_name: str,
    args: List[Any],
    context: str = "<user_code>",
) -> Any:
    """
    校验并在隔离子进程中执行用户代码中的目标函数，返回其返回值。

    - 代码先经过 AST 白名单校验，不通过直接拒绝（不做任何执行）；
    - 执行发生在 ``python -I`` 隔离子进程中，带超时与（POSIX）资源限制；
    - 函数缺失、执行报错或超时都会抛出异常，由调用方决定如何呈现。
    """
    validate_user_code(code, context)

    payload = json.dumps(
        {"code": code, "function": function_name, "args": args},
        default=str,
    )

    run_kwargs: Dict[str, Any] = {
        "input": payload,
        "capture_output": True,
        "text": True,
        "timeout": SUBPROCESS_TIMEOUT_SECONDS,
        # agent-studio 审查修复：最小环境变量 + 资源限制由子进程引导脚本内施加
        # （不再使用 preexec_fn，避免多线程进程中 fork 死锁）
        "env": _minimal_child_env(),
    }

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _CHILD_BOOTSTRAP],
            **run_kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"User code execution timed out after {SUBPROCESS_TIMEOUT_SECONDS}s"
        ) from exc

    stdout = (proc.stdout or "").strip()
    if not stdout:
        stderr = (proc.stderr or "").strip()[:500]
        raise RuntimeError(
            f"User code subprocess produced no output (exit={proc.returncode}): {stderr}"
        )
    try:
        outcome = json.loads(stdout)
    except ValueError as exc:
        raise RuntimeError("User code subprocess returned invalid JSON") from exc

    if not outcome.get("ok"):
        raise ValueError(str(outcome.get("error", "User code execution failed")))
    return outcome.get("value")


def to_plain_payload(results: List[Any]) -> List[Any]:
    """把结果对象浅拷贝为纯 dict，便于 JSON 序列化传给子进程。"""
    plain: List[Any] = []
    for item in results or []:
        if hasattr(item, "__dict__"):
            plain.append(dict(item.__dict__))
        else:
            plain.append(item)
    return plain
