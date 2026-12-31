import logging
import signal
import sys

from . import __version__, cli, config, logsetup, privileges, status, system, updates
from .history import History
from .worker import Control, Worker

log = logging.getLogger(__name__)


def _stop(signum, frame):
    # Python is PID 1 in the container, so SIGTERM is otherwise ignored until
    # docker's SIGKILL. SystemExit unwinds through the worker's `finally`,
    # which is what registers captions already written. No logging here: the
    # signal may land while the main thread holds the ring buffer's lock.
    raise SystemExit(0)


def install_stop_handlers():
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)


def _mcp(argv):
    """`scriptorium mcp`. Before any logging: its stdout carries a protocol."""
    try:
        from . import mcp_server
    except ImportError as e:
        print(f"scriptorium mcp needs the mcp extra ({e}). Install it with:\n"
              f'  uv tool install --python 3.12 "anastylosis-scriptorium[mcp]"',
              file=sys.stderr)
        return 2
    return mcp_server.main(argv)


def main(argv=None):
    if not system.in_container():
        argv = sys.argv[1:] if argv is None else argv
        # A folder of that name is still ./mcp.
        if argv[:1] == ["mcp"]:
            return _mcp(argv[1:])
    ring = logsetup.configure()
    install_stop_handlers()
    try:
        cfg = (config.from_env() if system.in_container()
               else cli.load_config(argv))
    except config.ConfigError as e:
        log.error("configuration error: %s", e)
        return 2
    system.prepare(cfg)
    if not privileges.drop_privileges(cfg):
        return 2

    store = status.Store()
    control = Control()

    # Started before the tag setup and any model pull so the page is
    # reachable while those are still running.
    history = History(cfg.watch.state_dir)
    try:
        status.serve(store, ring, control, cfg.server.host, cfg.server.port,
                     history=history, cfg=cfg)
    except (OSError, OverflowError) as e:
        log.error("could not open the status page on HTTP_HOST=%s HTTP_PORT=%s: %s",
                  cfg.server.host, cfg.server.port, e)
        return 2
    log.info("status page on http://%s:%d", cfg.server.host, cfg.server.port)
    if status.unprotected(cfg.server):
        log.warning(
            "WARNING: the status page has no password. Anyone who can reach port %d can see "
            "video titles, file paths, the settings and the log, and use its buttons. "
            "Set HTTP_PASSWORD, or %s.", cfg.server.port,
            f"publish the port to this computer only (127.0.0.1:8088:{cfg.server.port})"
            if system.in_container() else "HTTP_HOST=127.0.0.1")

    # A daemon thread: it never delays the model pull or the queue.
    updates.Checker(store, __version__, cfg.run.update_check).start()

    worker = Worker(cfg, store, control, history=history)
    log.info("scriptorium starting — %s", worker.library.label())
    try:
        worker.bootstrap()
    except Exception as e:
        log.error("startup failed: %s", e)
        return 1
    # After bootstrap: folder mode creates STATE_DIR there, and loading first
    # left the first run with nowhere to write.
    history.load()
    store.update(status="idle", scene=None, stage=None)
    try:
        return worker.run()
    except SystemExit:
        log.info("stopped")
        return 0


def run():
    sys.exit(main())


if __name__ == "__main__":
    run()
