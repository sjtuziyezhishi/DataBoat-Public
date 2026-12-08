"""Hold an advisory lock for the worker's entire process lifetime."""
import fcntl


def acquire(database):
    handle = open(str(database) + ".worker.lock", "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError("该任务库已有工作进程运行") from None
    return handle
