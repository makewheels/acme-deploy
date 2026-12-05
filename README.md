# tls-cert-manager

ACME（Let's Encrypt）证书自动续期 + 可插拔部署管道。使用 DNS-01 验证，私钥不出运行环境；证书签发后自动部署到目标云服务。为定时触发的无状态环境（云函数）设计，也可以跑在任何 cron 机器上。

## 架构

```
handler / cron
   │
   ├─ renewer.acme      ACME v2 客户端（Let's Encrypt，支持 staging）
   ├─ renewer.state     状态管理（账户密钥/域名密钥/证书，可同步到 OSS）
   ├─ renewer.dns       DNS 提供商插件（DNS-01 验证用）
   │    └─ alidns        阿里云 DNS
   └─ renewer.deploy    部署目标插件
        └─ oss_cname    阿里云 OSS 自定义域名证书绑定
```

新增一个 DNS 提供商或部署目标 = 在对应目录加一个文件并 `@register("名字")`，核心流程不用动。

## 运行方式

以下 SCF 流程需要包含腾讯云续签实现的版本，包括 `renewer/tencent.py`、`renewer/deploy/tencent_scf.py` 和支持 `CERT_DOMAINS` 的 `handler.py`。

### 腾讯云 SCF

1. 在本机配置 `tccli` 的 profile 或环境变量。部署脚本使用该身份创建或更新函数。

   ```bash
   uv run python scripts/deploy_scf.py --profile <profile> --region <region>
   ```

2. 在相同地域和命名空间中打开 `tls-cert-manager`，在函数配置里填入下表所列的环境变量。入口为 `handler.handler`，运行时为 Python 3.10，超时为 900 秒。
3. 在 SCF 控制台添加定时触发器，设置每天北京时间 05:00。若控制台按北京时间解析，填 `0 0 5 * * * *`；若按 UTC 解析，填 `0 0 21 * * * *`。保存前核对下一次触发时间。 [腾讯云定时触发器说明](https://cloud.tencent.com/document/product/583/9708)

### 本机 cron

在仓库根目录创建仅运行用户可读的 `.env`，填入下表所需变量。先在仓库根目录手动运行 `uv run python handler.py`。主机使用北京时间时，可配置以下任务。把目录和 `uv` 路径分别换成仓库的绝对路径和 `command -v uv` 的输出。

```cron
0 5 * * * cd /path/to/tls-cert-manager && /path/to/uv run python handler.py
```

## 环境变量表

| 变量 | 用途 | 从哪里获取或填写 |
|---|---|---|
| `CERT_DOMAINS` | 按域名逐个检查和续期，多个域名用英文逗号分隔 | 填写由阿里云 DNS 托管、需要续期的域名 |
| `LE_EMAIL` | Let's Encrypt 账户联系邮箱 | 填写证书维护者可收信的邮箱 |
| `ALIYUN_DNS_AK_ID` | 阿里云 DNS API 的 AccessKey ID | 在阿里云 RAM 创建专用身份并获取，写权限仅授予 `a4.fit` 的 TXT 记录 |
| `ALIYUN_DNS_AK_SECRET` | 对应的 AccessKey Secret | 与上面的 AccessKey ID 配对，从阿里云 RAM 创建凭证时获取 |
| `TENCENT_CERT_SECRET_ID` | 腾讯云证书 API 的 SecretId | 在腾讯云访问管理中为专用子用户创建，权限限于 SSL 查询、上传及 SCF 自定义域名查询、更新 |
| `TENCENT_CERT_SECRET_KEY` | 对应的 SecretKey | 与上面的 SecretId 配对，从腾讯云访问管理创建凭证时获取 |
| `DEPLOY_TARGET` | 证书部署目标 | 腾讯云部署填 `tencent_scf` |
| `DNS_PROVIDER` | DNS-01 验证使用的 DNS 提供商 | 阿里云万网填 `alidns` |
| `RENEW_BEFORE_DAYS` | 已有证书剩余有效期不超过该天数时续期 | 可选，默认 `30` |
| `ACME_ACCOUNT_KEY` | 复用 Let's Encrypt 的账户私钥 | 可选，从现有 ACME 账户安全取出 PEM 私钥 |
| `SCF_DOMAINS` | 指定要绑定的 SCF 自定义域名，多个域名用英文逗号分隔。省略后按证书域名查找已有的自定义域名 | 在腾讯云 SCF 控制台的自定义域名列表查看。SCF 将 `SCF_` 保留给平台变量，本机可直接设置此项。[腾讯云环境变量限制](https://cloud.tencent.com/document/product/583/30228) |
| `LE_STAGING` | 用 Let's Encrypt 测试 CA 签发并跳过部署 | 测试时填 `1`，正式运行时留空 |

## 换一张证书的手工步骤

1. 将 `CERT_DOMAINS` 临时设为要更换的域名，确认 `LE_STAGING` 未启用。若已有证书的有效期仍高于阈值，可临时提高 `RENEW_BEFORE_DAYS` 使本次检查进入续期。
2. 在 SCF 控制台手动测试运行一次，或在本机运行 `uv run python handler.py`。
3. 查看本次运行日志，确认 DNS 验证、签发、上传和预期的 SCF 域名绑定都成功。
4. 在腾讯云 SSL 证书列表核对新证书的域名和到期日期，再到 SCF 自定义域名列表核对绑定。核对后恢复原有的 `CERT_DOMAINS` 和续期阈值。

## 阿里云 OSS 旧版配置

### 快速开始（本地）

```bash
uv sync
cp .env.example .env   # 填入真实值
uv run python handler.py
```

建议先设 `LE_STAGING=1` 测试：staging 模式走 LE 测试 CA，只签发、不部署。请使用独立的 `STATE_DIR` 或 `STATE_OSS_URI`，以免覆盖正式续签状态。

### 配置

| 变量 | 必填 | 说明 |
|---|---|---|
| `CERT_DOMAIN` | ✓ | 要签发证书的域名 |
| `LE_EMAIL` | ✓ | Let's Encrypt 账户邮箱 |
| `ALIBABA_CLOUD_ACCESS_KEY_ID` / `ALIBABA_CLOUD_ACCESS_KEY_SECRET` | 本地✓ | 云函数上由 RAM 角色自动注入，无需配置 |
| `ALIBABA_CLOUD_SECURITY_TOKEN` | | STS 临时凭证 token，一般不手动配 |
| `DNS_PROVIDER` | | 默认 `alidns` |
| `DEPLOY_TARGET` | | 默认 `oss_cname` |
| `OSS_BUCKET` | oss_cname ✓ | 目标 bucket |
| `OSS_REGION` | | 不填则自动探测 |
| `LE_STAGING` | | `1` = 使用 staging CA，只签发不部署 |
| `RENEW_BEFORE_DAYS` | | 剩余天数不超过该值时续期，默认 `30` |
| `STATE_DIR` | | 状态目录，默认 `./state` |
| `STATE_OSS_URI` | | 如 `oss://bucket/.acme-deploy-state/`，无状态环境下持久化状态 |

### 在 GitHub Actions 运行

默认分支上的工作流每天 UTC 03:37（北京时间 11:37）检查，也可在 Actions 页面手动触发。不需要续期时仍视为检查成功。

1. 给 GitHub Actions 配置阿里云 OIDC 身份提供商和 RAM 角色。将角色信任限制到本仓库的默认分支，只授予续期所需权限。在 **Settings → Secrets and variables → Actions** 添加仓库变量 `ALIYUN_ROLE_ARN`、`ALIYUN_OIDC_PROVIDER_ARN`，以及 Secrets `CERT_DOMAIN`、`LE_EMAIL`、`OSS_BUCKET`、`STATE_OSS_URI`。可选变量为 `OSS_REGION`、`RENEW_BEFORE_DAYS`。工作流通过 OIDC 获取临时凭证，无需保存 AccessKey。
2. 从云函数迁移时，沿用同一个 `STATE_OSS_URI`。首次手动运行前先暂停旧定时触发器，避免两个任务同时操作 DNS 和状态；如需回退，先停用 Actions 再恢复旧触发器。
3. 每次成功检查都会把 UTC 时间提交到独立的 `renewal-status` 分支，不修改默认分支。失败或续期详情在 Actions 日志中查看；状态分支不含日志、域名或密钥。

公开仓库 60 天无活动时，GitHub 可能自动禁用定时工作流；不要把状态分支的提交视为保证。若被禁用，可在 Actions 页面重新启用。

### 部署到阿里云函数计算（FC）

1. 打包代码：`zip -r code.zip handler.py renewer/`
2. 依赖层（FC 是 x86_64 Linux，打包时指定平台）：
   ```bash
   uv pip install --python-platform x86_64-manylinux_2_28 --only-binary=:all: \
     --target layer/python acme cryptography dnspython josepy requests
   zip -r layer.zip layer/
   ```
3. 创建函数：Python 3.10+ runtime，上传 code.zip 和 layer.zip，入口填 `handler.handler`
4. 给函数的服务角色授权（RAM）：
   - alidns：`AddDomainRecord` / `DeleteDomainRecord` / `DescribeDomainRecords` / `GetMainDomainName`
   - oss：目标 bucket 的读写（`GetObject` / `PutObject` / cname 绑定相关权限）
   - 凭证由角色注入，函数环境变量里**不要**放 AK
5. 函数环境变量：`CERT_DOMAIN` / `LE_EMAIL` / `DNS_PROVIDER` / `DEPLOY_TARGET` / `OSS_BUCKET` / `STATE_OSS_URI`（必须，函数是无状态的）
6. 定时触发器：每天一次即可（证书剩余 30 天内才会真正续期），例如 `0 37 3 * * *`

## 扩展

新增 DNS 提供商（`renewer/dns/foo.py`）：

```python
from . import DNSProvider, register

@register("foo")
class FooDNS(DNSProvider):
    def __init__(self, cfg): ...
    def main_domain(self, domain): ...        # 返回域名的注册主域
    def add_txt(self, domain, rr, value): ... # 加 TXT 记录，返回记录句柄
    def delete_txt(self, record_id): ...      # 按句柄删除
```

新增部署目标（`renewer/deploy/bar.py`）：

```python
from . import Deployer, register

@register("bar")
class BarDeployer(Deployer):
    def __init__(self, cfg): ...
    def deploy(self, domain, fullchain_pem, key_pem): ...
```

然后在配置里设 `DNS_PROVIDER=foo` / `DEPLOY_TARGET=bar` 即可启用。

## License

MIT
