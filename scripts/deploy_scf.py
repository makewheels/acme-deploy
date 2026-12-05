"""Package the project and publish its code to Tencent Cloud SCF."""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from renewer.config import Config
from renewer.tencent import SCF_REGION, TencentAPIError, TencentClient

FUNCTION_NAME = "tls-cert-manager"
RUNTIME = "Python3.10"
HANDLER = "handler.handler"
COS_BUCKET = "tls-cert-manager-code-1253319037"
INFISICAL_PROJECT = "79c61872-d992-44c7-a5ae-d3e70e004e7f"
TRIGGER_NAME = "renew-daily"
TRIGGER_DESC = "0 0 4 * * * *"
NO_CLS = {"ClsLogsetId": "", "ClsTopicId": ""}
EXCLUDED = {".git", ".venv", "tests", "__pycache__", "scripts"}
SOURCE_FILES = ("handler.py", "pyproject.toml", "uv.lock", "README.md", "LICENSE")
NOT_FOUND = {
    "ResourceNotFound.Function",
    "ResourceNotFound.FunctionName",
    "InvalidParameterValue.FunctionName",
}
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
            "--only-binary", ":all:", "--require-hashes", "--link-mode", "hardlink",
            "-r", str(requirements),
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


def export_environment():
    result = subprocess.run(
        [
            "infisical", "export", "--projectId", INFISICAL_PROJECT, "--env", "dev",
            "--path", "/tls-cert-manager", "--format", "json", "--silent",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"Infisical 导出失败（退出码 {result.returncode}），请检查登录和目录权限")
    try:
        rows = json.loads(result.stdout)
        env = {row["key"]: row["value"] for row in rows}
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Infisical 导出的 JSON 格式无效") from None

    legacy_domains = env.pop("SCF_DOMAINS", "")
    if legacy_domains and not env.get("TENCENT_SCF_DOMAINS"):
        env["TENCENT_SCF_DOMAINS"] = legacy_domains
    env.setdefault("DEPLOY_TARGET", "tencent_scf")
    Config(env)
    if env["DEPLOY_TARGET"] == "tencent_scf" and not (
        (env.get("TENCENT_SECRET_ID") or env.get("TENCENT_CERT_SECRET_ID"))
        and (env.get("TENCENT_SECRET_KEY") or env.get("TENCENT_CERT_SECRET_KEY"))
    ):
        raise RuntimeError("Infisical 缺少运行时的 TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
    return {"Variables": [{"Key": key, "Value": value} for key, value in env.items()]}


def upload_zip(archive, tencent):
    from qcloud_cos import CosConfig, CosS3Client

    body = archive.read_bytes()
    key = f"{FUNCTION_NAME}/{hashlib.sha256(body).hexdigest()}.zip"
    cos = CosS3Client(CosConfig(
        Region=SCF_REGION,
        SecretId=tencent.secret_id,
        SecretKey=tencent.secret_key,
        Token=tencent.token,
    ))
    cos.put_object(Bucket=COS_BUCKET, Body=body, Key=key, EnableMD5=True)
    return {
        "CosBucketName": COS_BUCKET.rsplit("-", 1)[0],
        "CosObjectName": f"/{key}",
        "CosBucketRegion": SCF_REGION,
    }


def scf_call(client, action, params, *, ignore_codes=()):
    try:
        return client.call("scf", action, params)
    except TencentAPIError as error:
        if error.code in ignore_codes:
            return None
        # API 错误消息可能包含请求参数。只输出错误码和请求 ID。
        raise RuntimeError(
            f"SCF {action} 失败（{error.code}，RequestId={error.request_id}）"
        ) from None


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


def ensure_timer(call, identity):
    offset = 0
    while True:
        data = call("ListTriggers", {**identity, "Offset": offset})
        triggers = data.get("Triggers") or []
        if any(
            trigger["Type"] == "timer" and (
                trigger["TriggerName"] == TRIGGER_NAME
                or trigger.get("TriggerDesc") == TRIGGER_DESC
            )
            for trigger in triggers
        ):
            print("定时触发器已存在，跳过创建")
            return
        offset += len(triggers)
        if not triggers or offset >= data.get("TotalCount", 0):
            break
    created = call("CreateTrigger", {
        **identity,
        "TriggerName": TRIGGER_NAME,
        "Type": "timer",
        "TriggerDesc": TRIGGER_DESC,
        "Enable": "OPEN",
    })
    print(f"已创建定时触发器 {TRIGGER_NAME}（RequestId={created.get('RequestId')}）")


def deploy(workdir, namespace):
    sid = os.environ.get("TENCENT_SECRET_ID")
    skey = os.environ.get("TENCENT_SECRET_KEY")
    if not sid or not skey:
        raise RuntimeError("部署端缺少 TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
    tencent = TencentClient(
        sid, skey, token=os.environ.get("TENCENT_SESSION_TOKEN"), region=SCF_REGION
    )
    identity = {"FunctionName": FUNCTION_NAME, "Namespace": namespace}

    def call(action, params, **kwargs):
        if action == "GetFunction":
            params = {**params, "ShowCode": "FALSE"}
        return scf_call(tencent, action, params, **kwargs)

    current = call("GetFunction", identity, ignore_codes=NOT_FOUND)
    if current is not None:
        current = wait_active(call, identity, current)
        if current["Runtime"] != RUNTIME or current["Type"] != "Event":
            raise RuntimeError(f"{FUNCTION_NAME} 必须使用 {RUNTIME} 事件函数")
    environment = export_environment()
    code = upload_zip(build_zip(workdir), tencent)
    settings = {**identity, **NO_CLS, "MemorySize": 512, "Timeout": 600, "Environment": environment}
    if current is None:
        call("CreateFunction", {
            **settings, "Code": code, "CodeSource": "Cos", "Handler": HANDLER,
            "Runtime": RUNTIME, "Type": "Event", "AutoCreateClsTopic": "FALSE",
            "AutoDeployClsTopicIndex": "FALSE",
        })
    else:
        call("UpdateFunctionConfiguration", settings)
        verify_no_cls(wait_active(call, identity))
        call("UpdateFunctionCode", {
            **identity, **code, "CodeSource": "Cos", "Handler": HANDLER,
        })
    deployed = wait_active(call, identity)
    verify_no_cls(deployed)
    ensure_timer(call, identity)
    print(f"函数 {deployed['FunctionName']}")
    print(f"代码大小 {deployed['CodeSize']} bytes")
    print(f"更新时间 {deployed['ModTime']}")


def verify_no_cls(function):
    if any(function.get(field) for field in NO_CLS):
        raise RuntimeError(f"{FUNCTION_NAME} 仍关联 CLS，请在 SCF 控制台关闭日志投递后重试")


def stop(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="default", help="SCF namespace")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop)
    try:
        with TemporaryDirectory(prefix="tls-cert-manager-scf-") as workdir:
            deploy(Path(workdir), args.namespace)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
