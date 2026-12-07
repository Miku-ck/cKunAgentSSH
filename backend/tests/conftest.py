import shutil
import sys
from pathlib import Path

import pytest

# 让测试可以直接 import backend/ 下的模块（safety.py 等）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 降级落点：沙箱拒绝建目录时，库文件直接落在仓库根。前缀刻意带测试特征，
# 会话级清扫只认这两种前缀，绝不碰其他文件。
_ROOT_DB_PREFIXES = ("basedb-", "dbfile-")


def _close_pools() -> None:
    """关掉全部连接池。database 与 db/_conn 是两个独立池，漏一个句柄就
    释放不掉，Windows 下降级落点的库文件会永久残留。"""
    import database as db
    from db import _conn as _conn_mod

    db._close_all_connections()
    _conn_mod._close_all_connections()


def _sweep_root_db_files() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    for child in repo_root.iterdir():
        if child.name.endswith((".db", ".db-wal", ".db-shm", ".db-journal")) and \
                child.name.startswith(_ROOT_DB_PREFIXES):
            try:
                child.unlink()
            except OSError:
                pass


@pytest.fixture(scope="session", autouse=True)
def _sweep_tmp_workspace():
    """每轮测试前后把 _tmp/ 整个清干净（沙箱禁止系统 tmp，测试产物只能落在 _tmp/）。

    只靠 tmp_workspace 的逐目录 rmtree 会留孤儿：database 的连接池是
    keep-alive（close() = rollback 后保留底层句柄），进程退出前 _tmp 里的
    .db/.db-shm/.db-wal 一直开着，Windows 下 rmtree(ignore_errors=True)
    静默失败，目录就永久残留。这里每轮测试前后整目录清扫：上一轮进程
    退出后句柄已释放，可全部删掉；仍被占用的（如挂死进程持锁）由
    ignore_errors 兜底跳过，不阻塞测试。

    顺带清扫降级落点（仓库根的 basedb-*.db / dbfile-*.db）：降级是沙箱
    环境的常态路径，teardown 双池已关时能当场删掉，这里兜底上一轮残留。
    """
    base = Path(__file__).resolve().parent / "_tmp"

    def sweep() -> None:
        # 可能有 lingering 线程在各用例 teardown 之后又从池里摸了连接，先再关
        # 一次池，让根目录的降级库文件能被当场删掉；删不掉的留给下一轮兜底。
        _close_pools()
        if not base.is_dir():
            return
        for child in base.iterdir():
            shutil.rmtree(child, ignore_errors=True)
        _sweep_root_db_files()

    sweep()
    yield
    sweep()


@pytest.fixture(scope="session", autouse=True)
def _harden_socketpair():
    """Windows + py3.13 的 socket.socketpair 回退实现（AF_INET bind/listen/connect/accept）
    偶发在 accept 上死等（CPython gh-118761 类竞态，listen 与 connect 之间有窗口期），
    asyncio ProactorEventLoop 建 self-pipe 时命中即挂死整个测试会话——实测非确定性
    卡在套件 24% / 67% 两处（pytest-timeout dump 栈确认链路为
    asyncio.run → new_event_loop → ProactorEventLoop.__init__ → _make_self_pipe）。
    这里对回退路径加超时与重试：非 Windows 平台零影响，原生 socketpair 平台不触达。
    """
    import os
    import socket

    if os.name != "nt":
        return

    _orig = socket.socketpair

    def _socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
        for _ in range(3):
            lsock = socket.socket(family, type, proto)
            csock = ssock = None
            try:
                lsock.bind(("127.0.0.1", 0))
                lsock.listen(1)
                lsock.settimeout(5)
                csock = socket.socket(family, type, proto)
                # connect 同样要超时：本机实测回环 connect 的 SYN 会被静默丢弃，
                # 阻塞模式死等数分钟（py-spy 栈确认），只给 accept 加超时挡不住。
                csock.settimeout(5)
                csock.connect(lsock.getsockname())
                ssock, _ = lsock.accept()
                csock.settimeout(None)
                ssock.settimeout(None)
                return ssock, csock
            except OSError:
                for s in (ssock, csock):
                    if s is not None:
                        try:
                            s.close()
                        except OSError:
                            pass
            finally:
                lsock.close()
        raise OSError("socketpair retry exhausted on Windows")

    socket.socketpair = _socketpair
    try:
        yield
    finally:
        socket.socketpair = _orig


@pytest.fixture
def tmp_workspace():
    """工作区内的临时目录（沙箱禁止系统 tmp，pytest 默认 tmp_path 不可用）

    注意：不能用 tempfile.mkdtemp — Windows 下它给目录打限制性 ACL，
    沙箱进程随后读写该目录会被拒绝。普通 os.mkdir 继承默认 ACL，可用。
    """
    import uuid
    base = Path(__file__).resolve().parent / "_tmp"
    base.mkdir(exist_ok=True)
    d = base / f"wstest-{uuid.uuid4().hex[:8]}"
    d.mkdir()
    yield str(d)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def base_db():
    """真实 SQLite，返回库文件路径；进出各收一次连接池。

    正常环境：库落在独立的 `tests/_tmp/wstest-<uuid>/` 目录里（遗留由会话级
    `_sweep_tmp_workspace` 清扫）。

    降级路径：Windows 沙箱可能对「创建目录」整体拒绝（只放行仓库根），此时不再
    依赖 tmp_workspace，按 `db_file` 的口径直接在仓库根落一个独立库文件 ——
    用例间互不串库，teardown 自清理。
    """
    import os
    import uuid

    import database as db
    tests_dir = Path(__file__).resolve().parent
    try:
        d = tests_dir / "_tmp" / f"wstest-{uuid.uuid4().hex[:8]}"
        d.mkdir()
        db_path = os.path.join(str(d), "test.db")
        root_level = False
    except OSError:
        db_path = str(tests_dir.parents[1] / f"basedb-{uuid.uuid4().hex[:8]}.db")
        root_level = True
    db._close_all_connections()
    db.init_db(db_path)
    yield db_path
    _close_pools()
    if root_level:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(db_path + suffix)
            except OSError:
                pass


@pytest.fixture
def db_file():
    """真实 SQLite，返回库文件路径 —— 与 base_db 等价，但不建独立目录。

    `base_db` 依赖先建 `tests/_tmp/wstest-<uuid>/` 子目录；Windows 沙箱可能对
    「创建目录/文件」整体拒绝（只放行仓库根），那些用例就会全部 error。本 fixture
    先试 `tests/_tmp/`（正常环境的落点），被拒则回落到仓库根（沙箱唯一放行处）；
    文件名带 uuid，用例间互不串库，teardown 自清理，不依赖 `_sweep_tmp_workspace`。
    """
    import os
    import uuid

    import database as db
    here = Path(__file__).resolve().parent
    # parents: [0]=backend, [1]=仓库根（沙箱唯一放行处）
    candidates = [here / "_tmp", here.parents[1]]
    db_path = None
    for base in candidates:
        probe = base / f"dbfile-{uuid.uuid4().hex[:8]}.db"
        try:
            probe.write_bytes(b"")
        except OSError:
            continue
        probe.unlink(missing_ok=True)
        db_path = str(probe)
        break
    if db_path is None:
        raise RuntimeError("找不到可写目录：tests/_tmp 与仓库根均拒绝建文件")
    db._close_all_connections()
    db.init_db(db_path)
    yield db_path
    _close_pools()
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(db_path + suffix)
        except OSError:
            pass


@pytest.fixture
def runbook_db(base_db):
    """base_db + runbook_store 的建表 memo 复位（切库后必须重走 DDL）。"""
    import runbook_store as rstore
    rstore._reset_memo_for_tests()
    yield base_db
