"""Linux filesystem isolation for reviewer Codex processes, with no project mount.

Only system runtime files, one native executable, the existing auth file, schema
and a new empty output directory are available. No fallback to repository access.
"""
from pathlib import Path
import sys


def build_sandbox_command(argv, *, binary, auth_file, environment):
    binary, auth_file = Path(binary).resolve(), Path(auth_file).resolve()
    if not binary.is_file():
        raise ValueError("isolated review requires a native ELF Codex executable")
    with binary.open("rb") as executable:
        if executable.read(4) != b"\x7fELF":
            raise ValueError("isolated review requires a native ELF Codex executable")
    if not auth_file.is_file():
        raise ValueError("existing Codex auth.json required; no credential lookup fallback")
    if "--ignore-user-config" not in argv or "--ephemeral" not in argv or "--profile" in argv:
        raise ValueError("review runtime must ignore user profiles and remain ephemeral")
    inner = list(argv[1:])
    if inner[inner.index("--sandbox") + 1] != "read-only":
        raise ValueError("review runtime requires read-only sandbox")
    schema = Path(inner[inner.index("--output-schema") + 1]).resolve()
    output = Path(inner[inner.index("--output-last-message") + 1]).resolve()
    if output.parent != schema.parent / "review-output" or not schema.is_file():
        raise ValueError("dedicated per-call review output directory required")
    output.parent.mkdir(mode=0o700, exist_ok=True)
    if any(output.parent.iterdir()):
        raise ValueError("review output directory must be empty")
    command = ["bwrap", "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
               "--unshare-ipc", "--unshare-uts", "--cap-drop", "ALL", "--clearenv"]
    for source in ("/usr", "/lib", "/lib64"):
        command += ["--ro-bind-try", source, source]
    for name, target in (("bin", "usr/bin"), ("sbin", "usr/sbin")):
        command += ["--symlink", target, "/" + name]
    for source in ("/etc/ssl", "/etc/pki", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
        command += ["--ro-bind-try", source, source]
    command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/review", "/runtime", "/codex-home", "/input", "/output"):
        command += ["--dir", path]
    command += ["--ro-bind", str(binary), "/runtime/codex",
                "--ro-bind", str(auth_file), "/codex-home/auth.json",
                "--ro-bind", str(schema), "/input/output.schema.json",
                "--bind", str(output.parent), "/output"]
    selected = {"PATH": "/usr/bin:/bin", "HOME": "/review", "CODEX_HOME": "/codex-home", "TMPDIR": "/tmp"}
    selected.update({key: value for key, value in environment.items()
                     if key.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "LANG", "LC_ALL"}})
    for key, value in selected.items():
        command += ["--setenv", key, value]
    inner[inner.index("-C") + 1] = "/review"
    inner[inner.index("--output-schema") + 1] = "/input/output.schema.json"
    inner[inner.index("--output-last-message") + 1] = "/output/" + output.name
    return command + ["--chdir", "/review", "--", "/runtime/codex", *inner]


def run_isolated(runner, argv, *, binary, auth_file, input_text, cwd, env, timeout_seconds):
    if sys.platform != "linux":
        raise OSError("independent review filesystem isolation requires Linux bubblewrap")
    backend = env.get("EVOQUERY_REVIEW_ISOLATION_BACKEND", "bubblewrap")
    if backend == "chroot":
        from report_agent.review.chroot_runtime import run_chroot
        return run_chroot(runner, argv, binary=binary, auth_file=auth_file,
                          input_text=input_text, cwd=cwd, env=env,
                          timeout_seconds=timeout_seconds)
    if backend != "bubblewrap":
        raise ValueError("unsupported independent review isolation backend")
    command = build_sandbox_command(argv, binary=binary, auth_file=auth_file, environment=env)
    schema = Path(argv[argv.index("--output-schema") + 1])
    return runner.run(command, input_text=input_text, cwd=schema.parent,
                      env=env, timeout_seconds=timeout_seconds)
