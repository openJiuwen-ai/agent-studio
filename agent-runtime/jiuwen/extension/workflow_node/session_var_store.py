# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""会话变量 Redis 存储的进程内互斥。

会话变量以单个 JSON blob 存放在 ``global.vals.{workflow_id}.{conversation_id}``，
写路径为 GET → merge → SET，非原子。同一个 super-step 内多个变量赋值节点
并行持久化同一 blob 时，两个写者可能都先读到旧值、后写者覆盖先写者，导致
字段丢失（客户现场：issueList 被清空而 Xissues 保留）。

并行节点必在同一进程、同一事件循环内执行，故用事件循环级 ``asyncio.Lock``
按 store_key 串行化读改写即可消除该竞态；锁按 (loop, store_key) 弱引用持有，
进程内键空间增长可回收，不泄漏。
"""

from __future__ import annotations

import asyncio
import weakref

_SESSION_VAR_LOCKS: weakref.WeakValueDictionary = weakref.WeakValueDictionary()


def get_session_var_lock(store_key: str) -> asyncio.Lock:
    """返回指定会话变量 Redis key 的读改写互斥锁（按事件循环隔离）。"""
    lock_key = (id(asyncio.get_running_loop()), store_key)
    lock = _SESSION_VAR_LOCKS.get(lock_key)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_VAR_LOCKS[lock_key] = lock
    return lock
