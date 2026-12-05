"""Package the project and publish its code to Tencent Cloud SCF."""

import argparse
import base64
import json
import re
import signal
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
FUNCTION_NAME = "tls-cert-manager"
RUNTIME = "Python3.10"
HANDLER = "handler.handler"
TIMEOUT = 900
EXCLUDED = {".git", ".venv", "tests", "__pycache__", "scripts"}
SOURCE_FILES = ("handler.py", "pyproject.toml", "uv.lock", "README.md", "LICENSE")
NOT_FOUND = {"ResourceNotFound.Function", "ResourceNotFound.FunctionName"}
PENDING = {"Creating", "Updating"}


def build_zip(workdir):
    dependencies = workdir / "dependencies"
    requirements = workdir / "requirements.txt"
    with requirements.open("w") as output:
        subprocess.run(
            ["uv", "export", "--locked", "--no-dev", "--no-emit-project"],
            cwd=ROOT,
            stdout=output,
            check=True,
        )
    subprocess.run(
        [
            "uv", "pip", "install", "--target", str(dependencies),
            "--python-version", "3.10", "--python-platform", "x86_64-manylinux_2_28",
            "--only-binary", ":all:", "--require-hashes", "-r", str(requirements),
        ],
        cwd=ROOT,
        check=True,
    )
    archive_path = workdir / "function.zip"
    with ZipFile(archive_path, "w", ZIP_DEFLATED) as archive:
        for path in [*(ROOT / name for name in SOURCE_FILES), *(ROOT / "renewer").rglob("*.py")]:
            relative = path.relative_to(ROOT)
            if not path.is_symlink() and EXCLUDED.isdisjoint(relative.parts):
                archive.write(path, relative)
        for path in dependencies.rglob("*"):
            relative = path.relative_to(dependencies)
            if path.is_file() and path.suffix != ".pyc" and EXCLUDED.isdisjoint(relative.parts):
                archive.write(path, relative)
    return archive_path


def scf_call(action, cli_options, request_path, params, *, allow_missing=False):
    request_path.write_text(json.dumps(params), encoding="utf-8")
    result = subprocess.run(
        [
            "tccli", "scf", action, *cli_options, "--output", "json",
            "--cli-input-json", f"file://{request_path}",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if result.returncode:
        # tccli reports Tencent API errors on stderr as "[TencentCloudSDKException] code:...".
        match = re.search(r"\bcode:\s*([\w.]+)", result.stderr)
        code = match[1] if match else None
        if allow_missing and code in NOT_FOUND:
            return None
        reason = code or f"exit status {result.returncode}"
        raise RuntimeError(f"tccli scf {action} failed ({reason})")
    return json.loads(result.stdout)


def wait_active(call, identity, current=None):
    deadline = time.monotonic() + 300
    while True:
        if current is None:
            current = call("GetFunction", identity)
        status = current["Status"]
        if status == "Active":
            return current
        if status not in PENDING:
            raise RuntimeError(f"{FUNCTION_NAME} has SCF status {status}")
        if time.monotonic() >= deadline:
            raise RuntimeError(f"timed out waiting for {FUNCTION_NAME} to become Active")
        time.sleep(3)
        current = None


def deploy(workdir, args):
    cli_options = []
    for option in ("profile", "region"):
        if value := getattr(args, option):
            cli_options.extend((f"--{option}", value))
    identity = {"FunctionName": FUNCTION_NAME, "Namespace": args.namespace}

    def call(action, params, **kwargs):
        return scf_call(action, cli_options, workdir / "request.json", params, **kwargs)

    archive = build_zip(workdir)
    code = {"ZipFile": base64.b64encode(archive.read_bytes()).decode("ascii")}
    current = call("GetFunction", identity, allow_missing=True)
    if current is None:
        call("CreateFunction", {
            **identity, "Code": code, "CodeSource": "ZipFile", "Handler": HANDLER,
            "Runtime": RUNTIME, "Timeout": TIMEOUT,
        })
    else:
        current = wait_active(call, identity, current)
        if current["Runtime"] != RUNTIME:
            raise RuntimeError(f"{FUNCTION_NAME} must use {RUNTIME}; SCF cannot change its runtime")
        if current["Timeout"] != TIMEOUT:
            call("UpdateFunctionConfiguration", {**identity, "Timeout": TIMEOUT})
            wait_active(call, identity)
        call("UpdateFunctionCode", {
            **identity, "Code": code, "CodeSource": "ZipFile", "Handler": HANDLER,
        })
    deployed = wait_active(call, identity)
    print(f"函数 {deployed['FunctionName']}")
    print(f"代码大小 {deployed['CodeSize']} bytes")
    print(f"更新时间 {deployed['ModTime']}")


def stop(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="tccli profile")
    parser.add_argument("--region", help="SCF region (defaults to the tccli configuration)")
    parser.add_argument("--namespace", default="default", help="SCF namespace")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop)
    try:
        with TemporaryDirectory(prefix="tls-cert-manager-scf-") as workdir:
            deploy(Path(workdir), args)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
