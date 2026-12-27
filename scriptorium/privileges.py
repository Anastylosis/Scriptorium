"""Drop root after startup so subtitles are not written root-owned on the host."""

import logging
import os

log = logging.getLogger(__name__)


def drop_privileges(cfg) -> bool:
    """Returns False when a requested drop failed; the caller must stop."""
    ident = cfg.identity
    if ident.puid is None and ident.pgid is None:
        return True
    if not hasattr(os, "geteuid"):
        log.warning("PUID/PGID mean nothing on this system; ignoring them")
        return True
    if ident.puid is None:
        log.warning("PGID is set without PUID: subtitles will still be owned "
                    "by root. Set PUID too.")
    if os.geteuid() != 0:
        log.warning("PUID/PGID are set but the process is not root (uid %d); ignoring them",
                    os.geteuid())
        return True
    _hand_over_new_volumes(cfg)
    try:
        # setgroups and setgid need root, so they come before setuid.
        os.setgroups([])
        if ident.pgid is not None:
            os.setgid(ident.pgid)
        if ident.puid is not None:
            os.setuid(ident.puid)
    except OSError as e:
        log.error("could not drop privileges (PUID=%s PGID=%s): %s",
                  ident.puid, ident.pgid, e)
        return False
    _check_writable(cfg)
    return True


def _dirs(cfg):
    return [("MODEL_DIR", cfg.model.directory), ("STATE_DIR", cfg.watch.state_dir)]


def _hand_over_new_volumes(cfg):
    """Docker makes a new volume root's. Only an empty one is changed: what is
    in any other was put there by somebody."""
    ident = cfg.identity
    if ident.puid is None:
        return
    for name, path in _dirs(cfg):
        try:
            if os.stat(path).st_uid == 0 and not os.listdir(path):
                os.chown(path, ident.puid, -1 if ident.pgid is None else ident.pgid)
        except FileNotFoundError:
            continue
        except OSError as e:
            log.warning("could not hand %s %s over to PUID: %s", name, path, e)


def _check_writable(cfg):
    ident = cfg.identity
    uid = os.geteuid() if ident.puid is None else ident.puid
    gid = os.getegid() if ident.pgid is None else ident.pgid
    for name, path in _dirs(cfg):
        if name == "STATE_DIR" and not cfg.watch.dirs:
            continue
        if not os.access(_nearest_existing(path), os.W_OK):
            log.warning(
                "%s %s is not writable by uid:gid %d:%d; chown the volume behind it "
                "to %d:%d or the first write will fail",
                name, path, uid, gid, uid, gid)


def _nearest_existing(path):
    p = os.path.abspath(path)
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return p
