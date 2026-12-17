# 代码节点专用线程池

Runtime 的 LOCAL_CODE_EXEC_MODE 支持 inprocess（默认）、subprocess 和 threadpool。仅对可信本地工作流启用 threadpool。所有执行线程都与 Runtime 共享同一进程的权限和资源，不能借此隔离不可信代码。

## 路由

| 节点 | threadpool 模式的实际行为 |
| --- | --- |
| local 或未指定执行环境 | 当前 worker 的专用线程池 |
| sandbox，执行器已注册 | 优先使用远端 SandboxCodeRunner |
| sandbox，未注册或执行器创建失败 | 与 subprocess 一样，自动回退到本地执行器，此处为专用线程池 |
| sandbox，远端执行异常 | 异常文本含 timeout（忽略大小写）时不重试，其他异常在本地线程池重试一次 |

选择 sandbox 仍可能在 Runtime 本机执行代码。远端响应丢失时，本地重试可能重复产生副作用。请只在允许本地执行的可信环境使用，涉及写入的操作需保证幂等。

本地线程数不限制远端沙箱的调用量。JiuwenBox 内部使用的线程资源不受本参数控制。原有 inprocess 和 subprocess 路由保持兼容。

## 部署

在 Runtime 进程环境中设置以下参数，滚动重启所有 worker。无需重新发布工作流。以下数值为双 worker 的 48 并发测试示例，生产值需根据 CPU、内存、线程配额和请求分布调整。

~~~dotenv
LOCAL_CODE_EXEC_MODE=threadpool
CODE_THREADPOOL_WORKERS=32
CODE_THREADPOOL_QUEUE_SIZE=8
SECURITY_SANDBOX_TIMEOUT=360
~~~

- 每个 worker 独立限额。默认线程上限 8（`CODE_THREADPOOL_WORKERS`）、等待队列 16（`CODE_THREADPOOL_QUEUE_SIZE`）。队列为 0 时满载立即拒绝。执行软超时复用已有 `SECURITY_SANDBOX_TIMEOUT`（默认 300 秒），排队超时固定 5 秒。
- 能力与 `inprocess` 对齐：支持完整内置函数、Python 标准库及已安装第三方依赖，通过 `copy.deepcopy` 隔离输入，`main()` 须返回字典；沿用 `CODE_BLACK_LIST` 黑名单检查，并在任务私有命名空间内将 `os.system` 屏蔽为返回 `-1`（不修改宿主全局 `os.system`）。
- 普通 `print` 写入任务私有缓冲（上限 64 KB，按 UTF-8 字节截断，不修改全局 `sys.stdout`），并发任务间日志无串扰。
- 忙时返回 CODE_POOL_BUSY，排队与执行软超时分别为 CODE_QUEUE_TIMEOUT、CODE_RUN_TIMEOUT。终止排队任务会删除等待项。正在执行的 time.sleep 支持协作式取消。任意阻塞或死循环无法强制终止，直到函数实际结束才释放容量。
- 停机排空等待上限默认 15 秒，仅限制服务等待排空的时间。超时后仍有活跃线程时需由外部进程管理器处理。不能保证解释器立即退出。
- 通过启动日志 Code threadpool workers=... queue_size=... 核实容量。回滚时停止新流量、确认在途任务排空、恢复之前的 LOCAL_CODE_EXEC_MODE 并重启。回退到 inprocess 后发布版节点仍有锁竞争。
