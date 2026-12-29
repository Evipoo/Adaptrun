import os
import pwd
import stat
import sys

DATA_DIR = "/app/data"


def _log(msg: str) -> None:
    print(f"entrypoint: {msg}", file=sys.stderr)


def _chown_if_needed(path: str, uid: int, gid: int) -> None:
    try:
        st = os.lstat(path)
    except OSError as exc:
        _log(f"warning: failed to stat {path}: {exc}")
        return
    if stat.S_ISLNK(st.st_mode):
        return
    if st.st_uid == uid and st.st_gid == gid:
        return
    try:
        os.chown(path, uid, gid, follow_symlinks=False)
    except OSError as exc:
        _log(f"warning: failed to chown {path}: {exc}")


def _chown_tree(path: str, uid: int, gid: int) -> None:
    if not path:
        return
    try:
        st = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode):
        _log(f"warning: skipping symlink root {path}")
        return
    _chown_if_needed(path, uid, gid)
    if stat.S_ISDIR(st.st_mode):
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs:
                _chown_if_needed(os.path.join(root, name), uid, gid)
            for name in files:
                _chown_if_needed(os.path.join(root, name), uid, gid)


def _parse_id(env_name: str, default: int) -> int:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        if val <= 0:
            raise ValueError("must be > 0")
        return val
    except ValueError:
        _log(f"warning: invalid {env_name}={raw!r}; using default {default}")
        return default


DEFAULT_FORWARDED_ALLOW_IPS = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1,fc00::/7"


def _env(suffix: str, default: str = "") -> str:
    primary = f"RUNBUG_{suffix}"
    if primary in os.environ:
        return os.environ[primary]
    legacy = f"ADAPTRUN_{suffix}"
    if legacy in os.environ:
        return os.environ[legacy]
    return default


def _apply_proxy_header_flags(cmd: list[str]) -> list[str]:
    trust = _env("TRUST_PROXY_HEADERS", "").strip().lower() in ("1", "true", "yes", "on")
    if not trust or not cmd:
        return cmd
    exe = os.path.basename(cmd[0])
    if exe != "uvicorn":
        return cmd
    out = list(cmd)
    if "--proxy-headers" not in out:
        out.append("--proxy-headers")
    if not any(arg == "--forwarded-allow-ips" or arg.startswith("--forwarded-allow-ips=") for arg in out):
        allow_ips = _env("FORWARDED_ALLOW_IPS", "").strip() or DEFAULT_FORWARDED_ALLOW_IPS
        out.extend(["--forwarded-allow-ips", allow_ips])
    return out


def _resolve_docker_db_path(data_dir: str = DATA_DIR) -> None:
    default_db = os.path.join(data_dir, "runbug.db")
    legacy_db = os.path.join(data_dir, "adaptrun.db")
    configured = _env("DB_PATH", "").strip()
    if configured and configured != default_db:
        return
    if not os.path.exists(default_db) and os.path.exists(legacy_db):
        os.environ["RUNBUG_DB_PATH"] = legacy_db
        _log(f"using existing legacy database {legacy_db} (rename to {default_db} when ready)")


def main() -> None:
    _resolve_docker_db_path()
    cmd = _apply_proxy_header_flags(
        sys.argv[1:] or ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
    )
    if os.geteuid() == 0:
        pw = pwd.getpwnam("runbug")
        uid = _parse_id("PUID", pw.pw_uid)
        gid = _parse_id("PGID", pw.pw_gid)
        if os.path.islink(DATA_DIR):
            _log(f"warning: refusing to operate on symlink root {DATA_DIR}")
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
            _chown_tree(DATA_DIR, uid, gid)
        if uid == pw.pw_uid:
            os.initgroups(pw.pw_name, gid)
        else:
            os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
        os.environ["HOME"] = pw.pw_dir
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
