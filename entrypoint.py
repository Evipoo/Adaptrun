"""Container entrypoint: ensures bind-mounted data dir is writable by non-root `adaptrun`, then drops root privileges."""
import os
import pwd
import sys


def _chown_tree(path: str, uid: int, gid: int) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass
    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            for name in dirs:
                try:
                    os.chown(os.path.join(root, name), uid, gid)
                except OSError:
                    pass
            for name in files:
                try:
                    os.chown(os.path.join(root, name), uid, gid)
                except OSError:
                    pass


def main() -> None:
    cmd = sys.argv[1:] or ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
    if os.geteuid() == 0:
        pw = pwd.getpwnam("adaptrun")
        uid, gid = pw.pw_uid, pw.pw_gid
        db_path = os.getenv("ADAPTRUN_DB_PATH", "/app/data/adaptrun.db")
        dirs_to_fix = {"/app/data"}
        db_dir = os.path.dirname(os.path.abspath(db_path))
        if db_dir and db_dir not in ("/", "/app"):
            dirs_to_fix.add(db_dir)
        for d in dirs_to_fix:
            os.makedirs(d, exist_ok=True)
            _chown_tree(d, uid, gid)
        os.initgroups(pw.pw_name, gid)
        os.setgid(gid)
        os.setuid(uid)
        os.environ["HOME"] = pw.pw_dir
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
