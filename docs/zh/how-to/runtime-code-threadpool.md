# 代码节点专用线程池

**默认启用。** `LOCAL_CODE_EXEC_MODE` 默认值为 `threadpool`，Runtime 启动时自动创建专用线程池：本地执行节点（`exec_env=local`，需 `ALLOW_LOCAL_CODE_EXEC=true`）默认走本 worker 的专用线程池，指定发布版本并发执行时不再因共享实例锁串行而出现 #1845 的 504。未显式配置该变量即生效，滚动重启所有 Runtime worker 后完成切换。需要回退时可显式设置 `LOCAL_CODE_EXEC_MODE=inprocess` 或 `subprocess`。节点未配置 `exec_env` 时默认使用 sandbox，不受此开关影响。

Runtime 的 LOCAL_CODE_EXEC_MODE 支持 threadpool（默认）、inprocess 和 subprocess。仅对可信本地代码使用 threadpool，且仍需 `ALLOW_LOCAL_CODE_EXEC=true` 才允许本地执行。所有执行线程都与 Runtime 共享同一进程的权限和资源，不能借此隔离不可信代码。

## 路由

| 节点 | threadpool 模式的实际行为 |
| --- | --- |
| local | 当前 worker 的专用线程池（需 `ALLOW_LOCAL_CODE_EXEC=true`，否则拒绝执行） |
| sandbox，执行器已注册 | 使用远端 SandboxCodeRunner |
| sandbox，执行器未注册或创建失败 | 拒绝执行，不自动回退到本地 |
| sandbox，远端执行异常 | 超时或失败均直接报错，不重试、不回退到本地 |

本地执行仅在显式配置 `exec_env=local` 且 `ALLOW_LOCAL_CODE_EXEC=true` 时可用；沙箱失败不会回退到本地。请只在允许本地执行的可信环境使用。涉及写入的操作需保证幂等。

本地线程数不限制远端沙箱的调用量。JiuwenBox 内部使用的线程资源不受本参数控制。远端执行器直接查找 `flow_code_sandbox_sys_op`，无需先注册 `flow_code_sys_op`；本地 subprocess 模式仍需要后者。策略查找在创建执行器之前完成，`threadpool` 模式下未知执行环境以 `CODE_POLICY_DENIED` 拒绝。

工作流调用入口在所有模式下读取工作流时限，并在调用期间设置、退出时恢复 `workflow_deadline`。线程池使用它约束排队和执行时间，嵌套调用取较早的截止时间。

## 部署

默认已启用 threadpool。以下为双 worker 的 48 并发测试示例，可按需在 Runtime 进程环境中调整参数，滚动重启所有 worker 后生效。无需重新发布工作流。生产值需根据 CPU、内存、线程配额和请求分布调整。

~~~dotenv
LOCAL_CODE_EXEC_MODE=threadpool
CODE_THREADPOOL_WORKERS=32
CODE_THREADPOOL_QUEUE_SIZE=8
CODE_THREADPOOL_QUEUE_TIMEOUT=5
SECURITY_SANDBOX_TIMEOUT=360
~~~

### 容量与超时

| 参数 | 默认值 | 生效范围 |
| --- | --- | --- |
| CODE_THREADPOOL_WORKERS | 8 | 每个 worker 的执行线程数，1 到 128 |
| CODE_THREADPOOL_QUEUE_SIZE | 16 | 每个 worker 的等待项上限，0 到 1024。设为 0 时满载立即拒绝 |
| CODE_THREADPOOL_QUEUE_TIMEOUT | 5 | 排队上限，单位秒，必须为有限正数，允许小数 |
| LOCAL_CODE_EXEC_TIMEOUT | 900 | 本地执行兜底软超时，单位秒；节点配置 exceptionProcess.timeout 时优先取节点值，软超时从执行线程接手任务开始计算 |

按最忙的单个 worker 估算同时运行的代码节点数。48 个请求均匀分布到两个 worker、每个请求同时运行一个节点时，每个 worker 需要 24 个执行线程才能不排队。示例给每个 worker 32 个线程以容纳分布偏差。队列只吸收短时突发，增大队列不会提高执行吞吐量。

例如同一 worker 同时收到 9 个耗时 10 秒的节点，默认前 8 个执行，第 9 个可能在 5 秒后排队超时。若允许等待一轮，可把排队时间调到 10 秒以上并为执行保留时间。排队和执行均受工作流剩余预算约束。

| 错误码 | 发生条件 | 排查方向 |
| --- | --- | --- |
| CODE_POOL_BUSY | 执行名额和等待队列均满 | 降低并发，检查请求分布和线程占用 |
| CODE_POOL_UNAVAILABLE | 线程池未随 Runtime 生命周期启动或已停止 | 检查启动方式是否执行 lifespan，以及 LOCAL_CODE_EXEC_MODE 配置 |
| CODE_QUEUE_TIMEOUT | 排队上限或工作流截止时间已到 | 检查排队耗时与剩余预算 |
| CODE_RUN_TIMEOUT | 执行超过软时限或工作流剩余预算 | 检查节点耗时、外部依赖和执行时限 |

### 与 inprocess 的差异

- 支持 Python 标准库和已安装的第三方依赖，预置 `sys` 和 `io`。`main(args)` 须返回字典。
- 先检查容量，拒绝的请求不复制输入。直接执行的任务在执行线程中调用 `copy.deepcopy`。排队时，每个 worker 最多使用一个额外的快照线程按顺序提前复制，执行线程复用已开始的复制结果。调用方应在等待结果期间保持原输入不变，尤其不要在异步快照完成前并发修改嵌套对象。
- 节点内直接调用的 `print` 写入任务私有缓冲，按 UTF-8 字节截断到 64 KB。库函数内部调用的 `print`、显式写到其他文件的输出以及 `sys.stdout.write` 不进入 `function_log`，可能出现在服务日志。避免输出敏感信息。
- 沿用 `CODE_BLACK_LIST` 检查。节点中普通导入得到的 `os.system` 返回 -1，宿主模块不变。通过 `importlib`、原生 `builtins.__import__`、`sys.modules` 或已导入的库获取的真实模块不受任务代理限制。该模式只适用于可信代码，需要隔离时不要启用。
- 排队取消会删除等待项。代理提供的 `time.sleep` 支持协作式取消，包括星号导入。运行中的复制、任意阻塞或死循环无法强制中断，执行名额在执行线程实际结束后才释放。
- 停机排空等待上限默认 15 秒，仅限制服务等待排空的时间。超时后仍有活跃线程时需由外部进程管理器处理。不能保证解释器立即退出。
- 通过启动日志 Code threadpool workers=... queue_size=... queue_timeout=... 核实容量。回滚时停止新流量、确认在途任务排空，设置 `LOCAL_CODE_EXEC_MODE=inprocess` 或 `subprocess` 并重新滚动重启。回退到 inprocess 后发布版节点仍有锁竞争。
