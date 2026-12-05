import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from renewer.tencent import TencentAPIError
from scripts import deploy_scf


@pytest.mark.parametrize("existing", [False, True])
def test_deploy_scf_creates_or_updates_without_cls(existing, mocker, monkeypatch):
    monkeypatch.setenv("TENCENT_SECRET_ID", "deploy-id")
    monkeypatch.setenv("TENCENT_SECRET_KEY", "deploy-placeholder")
    monkeypatch.setenv("TENCENT_SESSION_TOKEN", "deploy-token")
    client_factory = mocker.patch.object(deploy_scf, "TencentClient", autospec=True)
    client = client_factory.return_value
    exported = {
        "CERT_DOMAINS": "api.example.com",
        "LE_EMAIL": "ops@example.com",
        "ALIYUN_DNS_AK_ID": "dns-id",
        "ALIYUN_DNS_AK_SECRET": "dns-placeholder",
        "TENCENT_SECRET_ID": "runtime-id",
        "TENCENT_SECRET_KEY": "runtime-placeholder",
        "SCF_DOMAINS": "api.example.com",
    }
    cli = mocker.patch.object(
        deploy_scf.subprocess,
        "run",
        return_value=CompletedProcess(
            [], 0, stdout=json.dumps([{"key": k, "value": v} for k, v in exported.items()])
        ),
    )
    build = mocker.patch.object(deploy_scf, "build_zip")
    code = {
        "CosBucketName": "tls-cert-manager-code",
        "CosObjectName": "/tls-cert-manager/test.zip",
        "CosBucketRegion": "ap-beijing",
    }
    upload = mocker.patch.object(deploy_scf, "upload_zip", return_value=code)
    function = {
        "FunctionName": "tls-cert-manager",
        "Runtime": "Python3.10",
        "Type": "Event",
        "Status": "Active",
        "CodeSize": 10,
        "ModTime": "test-time",
        "ClsLogsetId": "",
        "ClsTopicId": "",
    }
    trigger = {"Type": "timer", "TriggerName": "existing-timer", "TriggerDesc": "0 0 4 * * * *"}
    if existing:
        client.call.side_effect = [
            function, {}, function, {}, function, {"Triggers": [trigger]},
        ]
    else:
        missing = TencentAPIError("scf", "GetFunction", {"Code": "ResourceNotFound.Function"}, None)
        client.call.side_effect = [missing, {}, function, {"Triggers": []}, {}]

    deploy_scf.deploy(Path("unused"), "default")

    assert cli.call_args.args[0] == [
        "infisical", "export", "--projectId", "79c61872-d992-44c7-a5ae-d3e70e004e7f",
        "--env", "dev", "--path", "/tls-cert-manager", "--format", "json", "--silent",
    ]
    client_factory.assert_called_once_with(
        "deploy-id", "deploy-placeholder", token="deploy-token", region="ap-beijing"
    )
    upload.assert_called_once_with(build.return_value, client)
    requests = {request.args[1]: request.args[2] for request in client.call.call_args_list}
    assert all(request.args[0] == "scf" for request in client.call.call_args_list)
    config_action = "UpdateFunctionConfiguration" if existing else "CreateFunction"
    settings = requests[config_action]
    assert settings["FunctionName"] == "tls-cert-manager"
    assert settings["MemorySize"] == 512
    assert settings["Timeout"] == 600
    assert settings["ClsLogsetId"] == settings["ClsTopicId"] == ""
    runtime = {row["Key"]: row["Value"] for row in settings["Environment"]["Variables"]}
    assert runtime == {
        **{key: value for key, value in exported.items() if key != "SCF_DOMAINS"},
        "TENCENT_SCF_DOMAINS": "api.example.com",
        "DEPLOY_TARGET": "tencent_scf",
    }
    if existing:
        assert requests["UpdateFunctionCode"] == {
            **code,
            "FunctionName": "tls-cert-manager",
            "Namespace": "default",
            "CodeSource": "Cos",
            "Handler": "handler.handler",
        }
        assert "CreateTrigger" not in requests
    else:
        assert settings["AutoCreateClsTopic"] == "FALSE"
        assert settings["AutoDeployClsTopicIndex"] == "FALSE"
        assert settings["Runtime"] == "Python3.10"
        assert settings["Handler"] == "handler.handler"
        assert settings["CodeSource"] == "Cos"
        assert settings["Code"] == code
        assert requests["CreateTrigger"] == {
            "FunctionName": "tls-cert-manager",
            "Namespace": "default",
            "TriggerName": "renew-daily",
            "Type": "timer",
            "TriggerDesc": "0 0 4 * * * *",
            "Enable": "OPEN",
        }
