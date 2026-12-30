# coding: utf-8
"""进程内代码执行器 - 使用 exec() 在当前进程内执行代码

无子进程开销，适用于 exec_env=local 且 LOCAL_CODE_EXEC_MODE=inprocess 的场景。

并发模型（无跨请求共享可变状态，共享同一 runner 实例可安全并发）：
- 用户代码经 asyncio.to_thread 丢到工作线程执行（to_thread 会复制 ContextVar 上下文）；
- stdout 捕获走全局 sys.stdout 代理 + ContextVar 缓冲区，各线程写各自 buffer，
  不再改全局 sys.stdout；
- os.system 禁用走每次 exec 独立的 builtins 副本 + __import__ 拦截，不再全局
  mock.patch('os.system')；
- function_log 随单次调用返回（run_with_log），不再写实例属性；
- 因此不需要 _exec_lock，共享工作流实例（实例缓存命中）下并发调用互不阻塞、互不串扰。
"""

import asyncio
import builtins
import copy
import io
import os
import sys
import threading
import traceback
import types
from contextvars import ContextVar
from typing import Optional

from agent_runtime.extension.workflow_node.code_runner.base_code_runner import CodeRunner
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error

# 当前执行上下文的 stdout 捕获缓冲区；None 表示透传底层 stdout。
_capture_buffer: ContextVar[Optional[io.StringIO]] = ContextVar(
    "inprocess_code_capture_buffer", default=None
)

_proxy_lock = threading.Lock()
_real_import = builtins.__import__


class _ContextLocalStdout:
    """sys.stdout 代理：当前 context 有捕获 buffer 则写入，否则透传底层流。"""

    def __init__(self, fallback):
        self._fallback = fallback

    def write(self, s):
        buf = _capture_buffer.get()
        if buf is not None:
            return buf.write(s)
        return self._fallback.write(s)

    def flush(self):
        buf = _capture_buffer.get()
        if buf is not None:
            return None
        return self._fallback.flush()

    def __getattr__(self, name):
        return getattr(self._fallback, name)


def _ensure_stdout_proxy() -> None:
    """幂等安装 sys.stdout 代理；若被外部（pytest/用户代码）替换过则重新接管。"""
    if isinstance(sys.stdout, _ContextLocalStdout):
        return
    with _proxy_lock:
        if isinstance(sys.stdout, _ContextLocalStdout):
            return
        sys.stdout = _ContextLocalStdout(sys.stdout)


class _RestrictedOsModule(types.ModuleType):
    """os 代理模块：system 返回 -1，其余属性透传真实 os。"""

    def __init__(self, real_os):
        super().__init__("os")
        self._real_os = real_os
        real_all = getattr(real_os, "__all__", None)
        if real_all is not None:
            self.__all__ = list(real_all)

    def system(self, command):  # pylint: disable=unused-argument
        return -1

    def __getattr__(self, name):
        return getattr(self._real_os, name)


def _make_import(os_proxy):
    """构造 exec 命名空间专用的 __import__：拦截 os 模块，其余透传真实导入。"""

    def _import(name, global_ns=None, local_ns=None, fromlist=(), level=0):
        if level == 0 and (name in ("os", "posix", "nt") or name.startswith("os.")):
            return os_proxy
        return _real_import(name, global_ns, local_ns, fromlist, level)

    return _import


class InprocessCodeRunner(CodeRunner):
    """进程内代码执行器 - 使用 exec() 在当前进程内执行代码

    无子进程开销，适用于 exec_env=local 且 LOCAL_CODE_EXEC_MODE=inprocess 的场景。
    共享同一实例并发调用安全（执行期状态全部落在 ContextVar/返回值上）。
    """

    async def run(self, user_code: str, inputs: dict, timeout: int = 300) -> dict:
        result, _log = await self.run_with_log(user_code, inputs, timeout)
        return result

    async def run_with_log(
        self, user_code: str, inputs: dict, timeout: int = 300
    ) -> tuple[dict, str]:
        """在进程内执行用户代码，返回 (结果, function_log)。

        Args:
            user_code: 用户源代码（包含 main 函数定义）
            inputs: 输入参数字典，传递给 main 函数
            timeout: 超时时间（秒），进程内模式不使用此参数

        Returns:
            (result_dict, console_log) 元组

        Raises:
            Exception: 执行失败时抛出原始异常（异常对象附带 function_log 属性）
            BuildError: 返回值非 dict 时抛出

        Note:
            exec() 与 deepcopy 均为同步 CPU 活，通过 asyncio.to_thread 卸载到工作线程，
            不阻塞 event loop。同步 exec 无法被硬中断，timeout 仍不生效 —— 需硬超时请走
            subprocess 模式（LocalCodeRunner）。
        """
        _ensure_stdout_proxy()
        proxy_at_start = sys.stdout
        buffer = io.StringIO()
        token = _capture_buffer.set(buffer)
        try:
            return await asyncio.to_thread(self._exec_sync, user_code, inputs)
        finally:
            _capture_buffer.reset(token)
            # 用户代码可能改写 sys.stdout：恢复本次运行前的代理（对齐旧版 epilogue 语义）
            if sys.stdout is not proxy_at_start:
                sys.stdout = proxy_at_start

    @staticmethod
    def _build_builtins() -> dict:
        """构造本次 exec 独立的 builtins 字典（含 os 拦截 __import__）。"""
        builtins_copy = dict(vars(builtins))
        builtins_copy["__import__"] = _make_import(_RestrictedOsModule(os))
        return builtins_copy

    def _exec_sync(self, user_code: str, inputs: dict) -> tuple[dict, str]:
        """同步执行用户代码（由 run_with_log 在工作线程中调用）"""
        # 1. 深拷贝 inputs 防止污染
        inputs = copy.deepcopy(inputs)

        # 2. 构建执行代码：用户代码 + 调用 main(args)（stdout 捕获由 ContextVar 代理完成）
        exec_code = user_code + "\nres = main(args)\n"

        # 3. 执行代码（builtins 按次独立：os 代理拦截 os.system，不污染全局）
        env = {
            "args": inputs,
            "__builtins__": self._build_builtins(),
            "__name__": "__main__",
        }
        global_namespace = env
        local_namespace = env
        exec_exception = None
        error_log = None

        try:
            exec(exec_code, global_namespace, local_namespace)
        except Exception as e:
            error_log = traceback.format_exc()
            exec_exception = e

        # 4. 提取结果与 console_log
        res = local_namespace.get("res", {})
        buf = _capture_buffer.get()
        console_log = buf.getvalue() if buf is not None else ""

        # 5. 错误 traceback 追加到 console_log（对齐旧版截取逻辑）
        # +17 = len('local_namespace')，截取变量名之后的 traceback 部分
        if error_log is not None:
            idx = error_log.find("local_namespace")
            console_log += error_log[idx + 17:] if idx >= 0 else error_log

        # 6. 重新抛出异常（本次 function_log 挂在异常对象上，不写共享实例属性）
        if exec_exception is not None:
            try:
                exec_exception.function_log = console_log
            except (AttributeError, TypeError):
                pass
            raise exec_exception

        # 7. 返回值类型校验
        if not isinstance(res, dict):
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_SCHEMA_INVALID,
                comp_id="flow_code",
                reason="main() must return a dict",
                workflow="n/a",
            )

        return res, console_log
